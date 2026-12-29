"""Slash commands. They use no AI, so they work when the free limit is used up."""
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Callable, Dict, List, Optional

from app import calendar_out, mail
from app.cards import card_list, grouped_cards, page, todo_card
from app.config import now_local
from app.formatting import literal
from app.services import (
    calendar_service, chat_history_service, habit_service, mail_service, memory_service, plan_service, todo_service,
)

EVERYTHING = todo_service.EVERYTHING
MAX_CALENDAR = 40


@dataclass
class Answer:
    text: str
    todo_ids: List[int] = field(default_factory=list)  # shown as a checklist under the text
    keyboard: Optional[Dict] = None                    # or these buttons


def run_command(text: str, user_id: int, username: Optional[str]) -> Optional[Answer]:
    """None if it isn't a command, so the agent answers it instead."""
    name, _, args = text.partition(" ")
    command = _COMMANDS.get(name.lower().split("@")[0])
    if not command:
        return None
    answer = command(user_id, args.strip(), username)
    return answer if isinstance(answer, Answer) else Answer(answer)


def _number(args: str) -> Optional[int]:
    text = args.lstrip("#").strip()
    return int(text) if text.isdigit() and len(text) < 10 else None


def _start(user_id, args, username):
    chat_history_service.clear_chat_history(user_id)
    return (
        f"Hey {username or 'there'}, I'm Ghost. Just text me like you'd text a person: \"remind me to pay rent Friday\", "
        "\"what's on my plate?\", \"gym 4 times this week\". I'll keep track and nudge you on time, "
        "and I remember what you tell me about yourself.\n\n"
        "Tell me when you're at work, like \"office is 9 to 5:30 on weekdays\", and I'll plan around it.\n\n"
        "Fresh chat from here. Your todos and memories are still saved.\n\n"
        "Shortcuts that work even when the AI limit is used up:\n"
        "/today, /week, /todos, /add <title>, /done <id>, /del <id>, /undo\n"
        "/mail, /calendar, /events, /habits, /addhabit <name>, /log <id>\n"
        "/memories, /addmemory <text>, /delmemory <id>"
    )


def _today(user_id, args, username):
    todos, more = page(todo_service.actionable_todos(user_id), "/today", _number(args) or 1)
    events = todo_service.find_todos(user_id, kind="event", limit=EVERYTHING)
    text = "📝 *Todos for today*\n" + (card_list(todos) + more if todos else "Nothing due today.")
    if events:
        text += "\n\n📅 *Upcoming events*\n" + card_list(events[:3]) + (f"\n\n{len(events) - 3} more in /events" if len(events) > 3 else "")
    calendar = _calendar_lines(calendar_service.upcoming(user_id, 0), day_first=False)
    if calendar:
        text += "\n\n📱 *Calendar*\n" + calendar
    habits = _habit_lines(user_id)
    if habits:
        text += "\n\n🔥 *Habits*\n" + habits
    return Answer(text, [t["id"] for t in todos])


def _week(user_id, args, username):
    now = now_local()
    text = "🗓 *Your next 7 days*\n" + "\n".join(plan_service.week_lines(user_id, now))
    goals = plan_service.goal_lines(user_id)
    if goals:
        text += "\n\n🎯 *Goals*\n" + "\n".join(goals)
    planned = [t for t in todo_service.find_todos(user_id, limit=100)
               if t["due_time"] and now.date() <= t["due_date"] < now.date() + timedelta(days=7) and (t["kind"] == "event" or t["habit_id"])]
    if planned:
        text += "\n\n📅 *Planned*\n" + "\n".join(f"{t['due_date']:%a} {t['due_time']:%H:%M} {literal(t['title'])}" for t in planned)
    calendar = _calendar_lines(calendar_service.upcoming(user_id, 6))
    return text + (f"\n\n📱 *Calendar*\n{calendar}" if calendar else "")


def _calendar_lines(events, day_first: bool = True) -> str:
    lines = [f"{calendar_service.when(e, day_first)} {literal(e['title'])}" for e in events[:MAX_CALENDAR]]
    return "\n".join(lines + ([f"and {len(events) - MAX_CALENDAR} more"] if len(events) > MAX_CALENDAR else []))


def _calendar(user_id, args, username):
    """Both directions: todos shown on the iPhone, and appointments read from it."""
    new = args.lower() == "reset"
    url, seen = calendar_out.page_url(user_id, new), calendar_out.seen_at(user_id)
    if new:
        text = "The old address no longer works. Remove the old Ghost calendar on your iPhone, then add it again below."
    elif seen:
        text = f"📱 *Todos on your iPhone*\nA calendar app last fetched them {seen:%a %d %b %H:%M}."
    else:
        text = "📱 *Todos on your iPhone*\nNot added yet. Tap below, then Subscribe. Your todos with a date then show in the Calendar app."
    problem = calendar_service.problem(user_id)
    if calendar_service.is_connected(user_id):
        text += "\n\n📅 *From your iCloud calendar, next 2 weeks*\n" + (_calendar_lines(calendar_service.upcoming(user_id, 14)) or "Nothing in it.")
    if problem:
        text += f"\n\n{problem}"
    return Answer(text, keyboard={"inline_keyboard": [[{"text": "Add to iPhone Calendar", "url": url}]]} if url.startswith("https://") else None)


def _mail(user_id, args, username):
    if not mail_service.is_connected(user_id):
        return "Your email isn't connected."
    what = args.lower()
    if what in ("skipped", "senders"):
        text, keyboard = (mail.skipped_message if what == "skipped" else mail.senders_message)(user_id)
        return Answer(text, keyboard=keyboard)
    if what == "stats":
        return mail.stats_line(user_id)
    text, keyboard, ids, _ = mail.message(user_id, again=True)
    mail_service.mark_shown(user_id, ids)
    return Answer(text, keyboard=keyboard)


def _todos(user_id, args, username):
    todos, more = page(todo_service.find_todos(user_id, limit=EVERYTHING), "/todos", _number(args) or 1)
    return Answer(grouped_cards(todos, "Open todos") + more, [t["id"] for t in todos]) if todos else "No open todos."


def _events(user_id, args, username):
    events, more = page(todo_service.find_todos(user_id, kind="event", limit=EVERYTHING), "/events", _number(args) or 1)
    return grouped_cards(events, "Upcoming events") + more if events else "No upcoming events."


def _add(user_id, args, username):
    if not args:
        return "Usage: /add <title>"
    todo = todo_service.add_todo(user_id, args)
    return ("Already on your list.\n\n" if todo.get("existing") else "Added.\n\n") + todo_card(todo)


def _done(user_id, args, username):
    todo = todo_service.complete_todo(user_id, _number(args) or 0)
    return f"Done: {literal(todo['title'])}" if todo else "Todo not found. Usage: /done <id>"


def _delete(user_id, args, username):
    return "Deleted. /undo brings it back." if todo_service.delete_todo(user_id, _number(args) or 0) else "Todo not found. Usage: /del <id>"


def _undo(user_id, args, username):
    return literal(todo_service.undo_last(user_id) or "") or "Nothing to undo from the last 10 minutes."


def _habit_lines(user_id: int) -> str:
    return "\n".join(
        f"`{h['id']}` {h['name']}: " + (f"{h['done_this_week']} of {h['target']} this week" if h["target"]
                                        else f"{h['streak']} {'day' if h['frequency'] == 'daily' else 'week'} streak")
        for h in habit_service.list_habits(user_id) if h["target"] or h["frequency"] != "goal")


def _habits(user_id, args, username):
    return _habit_lines(user_id) or "No habits yet. Use /addhabit <name>"


def _add_habit(user_id, args, username):
    if not args:
        return "Usage: /addhabit <name>"
    habit_id = habit_service.create_habit(user_id, args)
    todo_service.log_other_change(user_id, "the new habit")
    return f"Tracking {args[:100]}. Log it with /log {habit_id}"


def _log(user_id, args, username):
    habit = habit_service.get_habit(user_id, _number(args) or 0)
    if not habit:
        return "Habit not found. See /habits for IDs."
    result = plan_service.log_done(user_id, habit, now_local().date())
    if result["success"] and "todo" not in result:
        todo_service.log_other_change(user_id, "the habit log")
    return result.get("message") or f"Done: {habit['name']}"


def _memories(user_id, args, username):
    return "\n".join(f"`{m['id']}` {m['content']}" for m in memory_service.list_memories(user_id)) or "Nothing saved yet."


def _add_memory(user_id, args, username):
    if not args:
        return "Usage: /addmemory <text>"
    if memory_service.is_secret(args):
        return "I don't store passwords, codes or card numbers."
    memory_id = memory_service.add_memory(user_id, args)
    todo_service.log_other_change(user_id, "the new memory")
    return f"Saved as {memory_id}."


def _del_memory(user_id, args, username):
    deleted = memory_service.delete_memory(user_id, _number(args) or 0)
    if not deleted:
        return "Memory not found. Usage: /delmemory <id>"
    chat_history_service.forget(user_id, deleted)
    todo_service.log_other_change(user_id, "the deleted memory")
    return f"Forgotten: {deleted}"


_COMMANDS: Dict[str, Callable] = {
    "/start": _start, "/today": _today, "/week": _week, "/todos": _todos, "/tasks": _todos, "/events": _events, "/calendar": _calendar, "/mail": _mail, "/email": _mail,
    "/add": _add, "/addtask": _add, "/done": _done, "/del": _delete, "/deltask": _delete, "/undo": _undo,
    "/habits": _habits, "/addhabit": _add_habit, "/log": _log,
    "/memories": _memories, "/addmemory": _add_memory, "/delmemory": _del_memory,
}
