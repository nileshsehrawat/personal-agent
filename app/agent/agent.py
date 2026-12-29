import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from groq import APIStatusError, RateLimitError

from app import checkin
from app.agent import intent
from app.agent.prompts import ANSWER_PERIODS, ANSWER_RULES, FORWARDED_RULES, RULES, SCHEDULED_RULES, get_context
from app.agent.registry import registry
from app.formatting import clean_reply, words
from app.llm_service import complete
from app.logs import log_failure
from app.services import calendar_service, chat_history_service, mail_service, todo_service

logger = logging.getLogger(__name__)

# Scheduled messages may only read, so a brief can never change the user's data
SCHEDULED_TOOLS = {"find_todos", "list_habits"}
READ_TOOLS = SCHEDULED_TOOLS | {"list_schedules", "plan_sessions", "look_up_calendar", "check_mail"}
# A forwarded message holds someone else's words, so it can be saved but can't change or delete anything
FORWARDED_TOOLS = SCHEDULED_TOOLS | {"add_todo"}
# Undo covers todos and plans. For these it has to say so, instead of reverting the message before
NOT_UNDOABLE = {"set_routine": "your usual hours", "set_day": "that day", "log_habit": "the habit log", "create_habit": "the new habit",
                "delete_habit": "the deleted habit", "add_schedule": "the new schedule", "update_schedule": "the schedule",
                "delete_schedule": "the deleted schedule", "add_memory": "what I remembered", "delete_memory": "the deleted memory"}
MAX_STEPS = 8
MAX_TOOL_CALLS = 15
MAX_BAD_TOOL_CALLS = 2
HISTORY_MESSAGES = 12
LATER_HISTORY = 4  # after the first step the model mostly words the result, and each call counts against 8,000 tokens a minute
HISTORY_CHARS = 1000  # per message; a pasted log shouldn't be sent again with every later message
TOO_LARGE = 413


@dataclass
class Run:
    """One message being answered."""
    user_id: int
    message: str
    previous: str               # the user's message before this one, empty if that was forwarded
    recent: str                 # what was said just before, by either side
    allowed: Set[str]           # tools
    ui: List[Dict[str, Any]]    # cards to show under the reply
    asked: Optional[str] = None # the question this may answer, see app/checkin.py
    forward_seen: bool = False  # the chat the model sees holds someone else's words
    done: List[str] = field(default_factory=list)       # what was saved, for the user if the model fails later
    saved: List[int] = field(default_factory=list)      # todos added or changed
    used: Set[str] = field(default_factory=set)         # tools that succeeded


class AgentFailed(Exception):
    """No answer from the model. str() is a message that is safe to show, and true about what was saved."""


def run_agent(user_message: str, user_id: int, scheduled: bool = False, forwarded: bool = False,
              ui: Optional[List[Dict[str, Any]]] = None) -> str:
    """
    Answers one message, calling tools as needed.

    scheduled: a schedule triggered the run. Only read tools are available, the chat history is left
    out, and nothing is saved to it.
    forwarded: the text is someone else's.
    ui: filled with cards and buttons that tools want shown under the reply.
    """
    ui = ui if ui is not None else []
    if forwarded:
        user_message = f"{chat_history_service.FORWARDED}\n{user_message}"
    history: List[Dict[str, Any]] = []
    past = {"summary": None, "hours_since": None}
    if not scheduled:
        past = chat_history_service.get_context(user_id, HISTORY_MESSAGES)
        history = _history(past["messages"])
        chat_history_service.add_chat_message(user_id, "user", user_message)

    asked = None if forwarded else checkin.asked(past.get("messages", []))
    # Sent as it is, a saved "remind me at 11:57" reads like a new request, and gets "Will do" for an answer
    prompt = f"The time has come for this saved instruction. Write the text to send now.\n<instruction>{user_message}</instruction>" \
        if scheduled else user_message
    messages = [
        {"role": "system", "content": SCHEDULED_RULES if scheduled else RULES},
        {"role": "system", "content": get_context(user_id, past["summary"], past["hours_since"])},
        *history,
        *([{"role": "system", "content": FORWARDED_RULES}] if forwarded else []),
        *([{"role": "system", "content": ANSWER_RULES.format(period=ANSWER_PERIODS[asked])}] if asked else []),
        {"role": "user", "content": prompt},
    ]
    allowed = SCHEDULED_TOOLS if scheduled else FORWARDED_TOOLS if forwarded else set(registry.names()) - (set() if asked else {"save_plan"})
    if "look_up_calendar" in allowed and not calendar_service.is_connected(user_id):
        allowed.discard("look_up_calendar")
    if "check_mail" in allowed and not mail_service.is_connected(user_id):
        allowed.discard("check_mail")
    said = [m["content"] for m in past.get("messages", []) if m["role"] == "user"]
    foreign = [text.startswith(chat_history_service.FORWARDED) for text in said]
    previous = said[-1] if said and not foreign[-1] else ""
    recent = "\n".join(m["content"] for m in past.get("messages", [])[-2:])
    run = Run(user_id, user_message, previous, recent, allowed, ui, forward_seen=any(foreign), asked=asked)
    try:
        reply = _loop(messages, run, len(history))
        if not scheduled and intent.claims_mail_action(user_message, reply):
            reply = "I can only read your mail, not answer, send or delete any. You'd have to do that one in your mail app."
    except Exception as e:
        # The type only: provider errors can quote the conversation
        logger.error(f"Agent failed: {type(e).__name__} {getattr(e, 'status_code', '')}")
        message = _failure_message(e, run.done, bool(ui))
        if not scheduled:
            chat_history_service.add_chat_message(user_id, "assistant", message)
        raise AgentFailed(message) from None
    if asked and run.saved and not any("todo_ids" in extra for extra in ui):
        ui.append({"todo_ids": list(dict.fromkeys(run.saved))})
    if not scheduled:
        chat_history_service.add_chat_message(user_id, "assistant", reply)
    return reply


def _history(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not messages:
        return []
    out = [{"role": m["role"], "content": _short(clean_reply(m["content"]) if m["role"] == "assistant" else m["content"])}
           for m in messages]
    # History holds no tool calls, so smaller models take old requests for unfinished ones and repeat them
    return out + [{"role": "system", "content": "Every request above is already handled and saved. "
                                                "Act only on the next message, using the chat above for context."}]


def _short(text: str) -> str:
    return text if len(text) <= HISTORY_CHARS else text[:HISTORY_CHARS] + " …(cut)"


def _loop(messages, run: Run, history_length: int) -> str:
    specs = registry.specs(run.allowed)
    bad_calls = calls = 0
    for _ in range(MAX_STEPS):
        try:
            answer = complete(messages=messages, temperature=0.5, tools=specs).choices[0].message
        except RateLimitError:
            raise
        except APIStatusError as e:
            if e.status_code == TOO_LARGE and history_length:
                del messages[2:2 + history_length]
                history_length = 0
                continue
            # The provider rejects tool calls whose arguments don't match the schema. Ask for a corrected one.
            if "tool_use_failed" in str(e) and bad_calls < MAX_BAD_TOOL_CALLS:
                bad_calls += 1
                messages.append({"role": "system", "content": f"Your last tool call was rejected: {str(e)[:400]} Correct the arguments and call it again."})
                continue
            raise
        if not answer.tool_calls:
            reply = clean_reply(answer.content)
            if not reply:
                raise RuntimeError("empty reply")
            return reply
        messages.append({"role": "assistant", "content": answer.content, "tool_calls": [
            {"id": c.id, "type": c.type, "function": {"name": c.function.name, "arguments": c.function.arguments}}
            for c in answer.tool_calls]})
        for call in answer.tool_calls:
            calls += 1
            result = _run_tool(call.function, run) if calls <= MAX_TOOL_CALLS else \
                {"success": False, "message": "Too many actions for one message. Tell the user what is left."}
            if isinstance(result, dict):
                run.ui.extend(result.pop("_ui", []))
                if result.get("success"):
                    run.used.add(call.function.name)
                    if call.function.name in ("add_todo", "update_todo"):
                        run.saved.append(result["todo"]["id"])
                    if call.function.name == "save_plan":
                        run.saved += [t["id"] for t in result["todos"]]
                    if call.function.name not in READ_TOOLS:
                        run.done.append(_describe(call.function.name, result))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, ensure_ascii=False)})
        if run.used == {"check_mail"} and len(answer.tool_calls) == 1 and intent.is_only_a_mail_question(run.message):
            return "Here's your mail."  # the list says it all, and a second call would use up the limit for this minute
        extra = history_length - LATER_HISTORY - 1  # the last entry is the note about old requests
        if extra > 0:
            del messages[2:2 + extra]
            history_length -= extra
    raise RuntimeError("too many steps")


def _run_tool(function, run: Run) -> Any:
    name = function.name
    if name not in run.allowed:
        return {"success": False, "message": f"'{name}' is not available here."}
    try:
        args = json.loads(function.arguments or "{}")
        assert isinstance(args, dict)
    except (ValueError, AssertionError):
        return {"success": False, "message": "The arguments were not valid JSON."}
    # "I moved to Springfield" replaces an old memory: it doesn't ask for a deletion, but the new fact shows why
    replaces = name == "delete_memory" and "add_memory" in run.used and not run.forward_seen
    if run.forward_seen and _needs_own_words(run, name, args):
        return {"success": False, "message": "Not done: a forwarded message came shortly before, so a plain yes or no isn't enough. "
                                             "Ask the user to say what to remove or change, like 'delete the rent todo'."}
    if not replaces and not intent.is_asked_for(run.message, name, args, run.previous):
        return {"success": False, "message": "Not done: the user's message doesn't ask for that. " + (
            "If a new fact replaces it, call add_memory first, then this again." if name == "delete_memory" else "Ask them first if it is needed.")}
    todo = _todo(run, name, args)
    week = intent.skipped_week(run.message)
    if todo and todo["habit_id"] and args.get("status") == "cancelled" and week:  # one by one, each would be made up for
        return {"success": False, "message": f"Not done: that is the whole week. Call plan_sessions once with name '{todo['title']}', times 0, week '{week}'."}
    try:
        due = todo["due_date"] if todo and args.get("due_time") else None
        args = intent.check(run.message, name, args, previous=run.previous, recent=run.recent, due=due)
    except ValueError as e:
        return {"success": False, "message": str(e)}
    if name in ("add_todo", "save_plan") and intent.says_finished(run.message):
        args, already = _without_finished(run.user_id, name, args)
        if already:
            return {"success": False, "message": f"Nothing added: {already} is already done and in the log. Say so, and don't add it again."}
    if name == "save_plan":
        args = {**args, "period": run.asked}
    result = registry.execute(name, args, run.user_id)
    if name in NOT_UNDOABLE and result.get("success") and "todo" not in result:
        try:
            todo_service.log_other_change(run.user_id, NOT_UNDOABLE[name])
        except Exception as e:  # the change itself is saved, so this must not look like a failure
            log_failure(logger, "Undo note failed", e)
    return result


def _without_finished(user_id: int, name: str, args: Dict[str, Any]):
    """
    "I finished X, log Y too" must not put X back on the list. Returns the arguments without what was just completed,
    and a title if nothing is left of them.
    """
    def finished(item):
        title = item.get("title") if isinstance(item, dict) else None
        return todo_service.just_finished(user_id, title) if isinstance(title, str) else []
    if name == "add_todo":
        found = finished(args)
        return args, found[0]["title"] if found else None
    items = args.get("items")
    if not isinstance(items, list) or not items:
        return args, None
    left = [i for i in items if not finished(i)]
    return {**args, "items": left}, None if left else finished(items[0])[0]["title"]


def _needs_own_words(run: Run, name: str, args: Dict[str, Any]) -> bool:
    """
    True for a removal or schedule change that rests on a plain no, or on a bare "yes" the user's own message before it doesn't explain.
    What they said yes to may then come from a forwarded message, or from the assistant's answer to one.
    """
    if intent.is_asked_for("", name, args):  # it never needs asking
        return False
    previous = intent.without_a_plain_no(run.previous)
    if not intent.agrees(run.message):
        todo = _todo(run, name, args)
        if todo and set(words(todo["title"])) & set(words(run.message)):  # "no gym today" names what it is about
            return False
        return not intent.is_asked_for(intent.without_a_plain_no(run.message), name, args, previous)
    return intent.agrees(run.previous) or not intent.is_asked_for(previous, name, args)


def _todo(run: Run, tool: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The todo as it is before an update."""
    if tool != "update_todo":
        return None
    todo_id = str(args.get("todo_id")).strip().lstrip("#")
    return todo_service.get_todo(run.user_id, int(todo_id)) if todo_id.isdigit() and len(todo_id) < 10 else None


def _describe(tool: str, result: Dict[str, Any]) -> str:
    todo = result.get("todo")
    if todo:
        verb = "Done" if tool == "complete_todo" else "Saved"
        return f"{verb}: {todo['title']}" + (f" ({todo['due']})" if todo["due"] else "")
    return result.get("message") or {"add_memory": "Saved that fact", "add_schedule": "Saved that schedule",
                                     "set_routine": "Saved your hours", "set_day": "Noted that day"}.get(tool, "Saved a change")


def _failure_message(error: Exception, done: List[str], has_cards: bool) -> str:
    limited = isinstance(error, RateLimitError)
    if done:
        reason = "I've hit the free AI limit" if limited else "something broke on my end"
        return "\n".join(done) + f"\n\nThat part is saved, but {reason} before I could finish. Send the rest again if anything is missing."
    if has_cards:
        return "Here's what I'd suggest."
    if limited:
        return "I've hit the free AI limit, so I can't chat right now. Reminders still go out, and /todos, /add and /done still work."
    return "Something broke on my end and nothing was saved. Try again in a moment."
