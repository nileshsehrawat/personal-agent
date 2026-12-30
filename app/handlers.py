"""What happens for each Telegram message and button tap.

Tools can ask for more to be shown under a reply. Each entry in ui is one of:
  {"card": text, "keyboard": markup, "draft_id": ...}   a card with its own buttons. One for a plan that was replaced since is left out.
  {"todo_ids": [...]}                              todos to list, chosen by the app instead of the model."""
import logging
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from app import delivery
from app.agent import AgentFailed, run_agent
from app.agent.digest import digest_chat
from app.cards import card_list, expand_cards, listed_ids, without_lists
from app.commands import run_command
from app.config import now_local
from app.logs import log_failure
from app.services import mail_service, plan_service, schedule_service, todo_service, user_service
from app.telegram_service import (
    answer_callback, checklist_ids, checklist_keyboard, edit_buttons, is_left_today, send_message, send_typing,
    without_rows,
)

logger = logging.getLogger(__name__)

MAX_CHECKLIST = 99  # Telegram allows 100 buttons, one is for moving the rest
_LISTED = re.compile(r"^[ \t]*(?:[-*•]|\d+[.)]) .*\n?", re.M)
_TIME = re.compile(r"\d{1,2}:\d{2}")


def _without_offered(reply: str, cards: List[str]) -> str:
    """Leaves out listed lines with a time the plan card shows too."""
    times = {t for card in cards for t in _TIME.findall(card)}
    times |= {f"{int(t[:-3]) % 12 or 12}{t[-3:]}" for t in times}
    return _LISTED.sub(lambda line: "" if times & set(_TIME.findall(line[0])) else line[0], reply).strip()


def _checklist(user_id: int, ids: List[int], open_only: bool = False):
    """Checklist buttons for these todos as they are now. Events are left out, they end by themselves."""
    todos = [t for t in todo_service.get_todos(user_id, ids)
             if t["kind"] == "task" and not (open_only and t["status"] in ("done", "cancelled"))]
    return checklist_keyboard(todos[:MAX_CHECKLIST], now_local().date())


# --- messages --------------------------------------------------------------------

Reply = Dict[str, Any]  # one message to send: text and reply_markup


def _reply(text: str, reply_markup: Optional[Dict[str, Any]] = None) -> Reply:
    return {"text": text, "reply_markup": reply_markup}


def send_replies(chat_id: int, replies: List[Reply]) -> List[Reply]:
    """Sends them in order. Returns the ones still to be sent, if Telegram can't be reached."""
    for n, reply in enumerate(replies):
        if not send_message(chat_id, reply["text"], reply_markup=reply["reply_markup"]):
            return replies[n:]
    return []


def on_message(message: Dict[str, Any], save: Callable[[List[Reply]], None] = lambda _: None) -> bool:
    """save keeps the finished answer, so it can be sent later without doing the work again. False if some of it still has to be."""
    replies = _answer(message)
    save(replies)
    left = send_replies(message["chat_id"], replies)
    if left:
        save(left)
    return not left


def _answer(message: Dict[str, Any]) -> List[Reply]:
    chat_id, text, forwarded = message["chat_id"], message["text"], bool(message.get("forwarded"))
    if not text:
        return [_reply("I can only read text for now, not photos, files or voice notes.")]
    try:
        user_id = user_service.get_or_create_user(chat_id, message.get("username"))
        if text.lower().startswith("/mail"):  # reading the mailboxes takes a while
            send_typing(chat_id)
        with todo_service.user_action():
            answer = run_command(text, user_id, message.get("username")) if text.startswith("/") and not forwarded else None
            if answer:
                return [_reply(answer.text, answer.keyboard or _checklist(user_id, answer.todo_ids, open_only=True))]
            return _chat(chat_id, user_id, text, forwarded)
    except Exception as e:
        log_failure(logger, "Message failed", e)
        return [_reply("Something went wrong on my side. Check /todos, then try again.")]
    finally:
        delivery.arm()  # it may have added a reminder due soon


def after_message(message: Dict[str, Any]) -> None:
    """Background work once the message is answered and closed."""
    user_id = user_service.get_user_id(message["chat_id"])
    if user_id:
        digest_chat(user_id)


def _chat(chat_id: int, user_id: int, text: str, forwarded: bool) -> List[Reply]:
    """The agent decides whether to chat or call tools."""
    send_typing(chat_id)
    ui: List[Dict[str, Any]] = []
    try:
        reply = run_agent(text, user_id, forwarded=forwarded, ui=ui)
    except AgentFailed as e:
        reply = str(e)
    if any("draft_id" in extra for extra in ui):  # the card has the times, models like to repeat them
        reply = _without_offered(reply, [extra["card"] for extra in ui if "draft_id" in extra]) or "Here's what I'd suggest."
    chosen = [i for extra in ui for i in extra.get("todo_ids", [])]
    if chosen:  # the app picked the todos to list, whatever the model wrote
        reply = f"{without_lists(reply)}\n\n{card_list(todo_service.get_todos(user_id, chosen))}".strip()
    ids = chosen or listed_ids(reply)
    if not chosen:
        reply = expand_cards(reply, todo_service.get_todos(user_id, ids))
    # A plan changed twice in one message leaves cards whose draft is gone
    live = plan_service.live_drafts(user_id, [extra["draft_id"] for extra in ui if "draft_id" in extra])
    cards = list({extra["card"]: extra for extra in ui if "card" in extra and extra.get("draft_id") in live | {None}}.values())
    first = []
    if cards and not ids:
        cards[0] = {**cards[0], "card": f"{reply}\n\n{cards[0]['card']}"}
    else:
        first = [_reply(reply, _checklist(user_id, ids, open_only=True))]
    return first + [_reply(card["card"], card["keyboard"]) for card in cards]


def on_interrupted(message: Dict[str, Any]) -> bool:
    return send_message(message["chat_id"], f"I couldn't finish answering \"{message['text'][:80]}\". "
                                     "Part of it may be saved, so check /todos before sending it again.")


# --- button taps -------------------------------------------------------------------

def on_tap(tap: Dict[str, Any]) -> None:
    """
    callback_data is '<group>:<action>:<id>[:<more>]'. Groups: t one reminder, c checklist, p plan, s scheduled message, m mail.
    A tap that a restart cut short runs again, so every action must be safe to repeat.
    """
    group, action, raw_id, *more = (tap["data"].split(":") + ["", "", ""])[:4]
    act = {"t": _reminder_tap, "c": _checklist_tap, "p": _plan_tap, "s": _schedule_tap, "m": _mail_tap}.get(group)
    user_id = user_service.get_user_id(tap["chat_id"])
    if not act or not user_id or not raw_id.isalnum():
        answer_callback(tap["id"], "That button no longer works")
        return
    try:
        with todo_service.user_action() as batch:
            note, keyboard = act(user_id, action, raw_id, more[0], tap, batch)
        answer_callback(tap["id"], note)
        if keyboard is not KEEP:
            edit_buttons(tap["chat_id"], tap["message_id"], keyboard)
    except Exception as e:
        log_failure(logger, "Tap failed", e)
        answer_callback(tap["id"], "Something went wrong")
    finally:
        delivery.arm()


KEEP = object()  # leave the buttons as they are


def _undo_keyboard(batch: str) -> Dict[str, Any]:
    return {"inline_keyboard": [[{"text": "Undo", "callback_data": f"p:u:{batch}"}]]}


def _reminder_tap(user_id, action, raw_id, more, tap, batch):
    todo = todo_service.get_todo(user_id, int(raw_id))
    if not todo:
        return "That todo is gone", None
    if action == "k":
        return "Got it", None
    # A second tap, or one replayed after a restart, changes nothing and keeps the Undo of the first
    earlier = todo_service.last_batch(user_id, todo["id"])
    undo = _undo_keyboard(earlier) if earlier else None
    if action == "d":
        if todo["status"] == "done":
            return f"Done: {todo['title']}", undo
        todo_service.complete_todo(user_id, todo["id"])
        return f"Done: {todo['title']}", _undo_keyboard(batch)
    if todo["status"] not in todo_service.OPEN_STATUSES:
        return "That one is already closed", undo
    if not todo["reminded_at"] and todo["remind_at"]:
        return f"Already set for {todo['remind_at']:%a %H:%M}", undo if todo["kind"] == "task" else None
    if action == "h":
        moved = todo_service.snooze_todo(user_id, todo["id"], hours=1)
        if moved["kind"] == "event":
            return "I'll remind you again in 10 minutes", None
        return f"Moved to {todo_service.due_label(moved)}", _undo_keyboard(batch)
    if action == "t":
        moved = plan_service.push_to_later(user_id, todo)
        if not moved:
            return "No other day suits this one, so it stays", KEEP
        return f"Moved to {todo_service.due_label(moved)}", _undo_keyboard(batch)
    return "That button no longer works", KEEP


def _checklist_tap(user_id, action, raw_id, more, tap, batch):
    ids = checklist_ids(tap.get("reply_markup"))
    if action == "m":
        today = now_local().date()
        left = [t for t in todo_service.get_todos(user_id, ids) if is_left_today(t, today)]
        moved = [t for t in left if plan_service.push_to_later(user_id, t)]
        stay = len(left) - len(moved)
        return f"Moved {len(moved)}" + (f", no other day suits {stay}" if stay else ""), _checklist(user_id, ids)
    todo = todo_service.get_todo(user_id, int(raw_id))
    if not todo:
        return "That todo is gone", _checklist(user_id, ids)
    # 'x' is on messages sent before December 25: it meant "the other state"
    done = action == "d" or (action == "x" and todo["status"] != "done")
    (todo_service.complete_todo if done else todo_service.reopen_todo)(user_id, todo["id"])
    return f"{'Done' if done else 'Reopened'}: {todo['title']}", _checklist(user_id, ids)


def _schedule_tap(user_id, action, raw_id, more, tap, batch):
    """Paused, not deleted, so it can come back."""
    rows = [row for row in (tap.get("reply_markup") or {}).get("inline_keyboard", []) if all(b.get("callback_data") != tap["data"] for b in row)]
    stopped = schedule_service.update_schedule(user_id, int(raw_id), enabled=False)
    return f"Stopped. Say \"resume {stopped['name']}\" to get it back" if stopped else "That message is gone", {"inline_keyboard": rows} if rows else None


def _mail_tap(user_id, action, raw_id, more, tap, batch):
    if action == "s":  # the mails whose buttons are still there
        data = [(b.get("callback_data") or "").split(":") for row in (tap.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]
        return mail_service.seen(user_id, [int(d[2]) for d in data if d[:2] == ["m", "t"]]), None
    act = {"t": mail_service.make_todo, "i": mail_service.ignore, "a": mail_service.always, "r": mail_service.drop_rule}.get(action)
    if not act:
        return "That button no longer works", KEEP
    note = act(user_id, int(raw_id))
    # The mail's own row goes. In a list with several mails in a row, only its button
    rows = [[b for b in row if (b.get("callback_data") or "").split(":")[-1] != raw_id] for row in (tap.get("reply_markup") or {}).get("inline_keyboard", [])]
    rows = [row for row in rows if row and (len(rows) > 2 or row[0]["callback_data"] != "m:s:0")]
    return note, {"inline_keyboard": rows} if rows else None


def _plan_tap(user_id, action, raw_id, more, tap, batch):
    # A message can offer several moves; the other ones stay
    others = without_rows(tap.get("reply_markup"), tap["data"])
    rest = {"inline_keyboard": others} if others else None
    if action == "k":
        return "Left as it is", None
    if action == "u":
        return todo_service.undo_last(user_id, batch=raw_id) or "Too late to undo that", rest
    if action == "x":
        return "Okay, dropped" if plan_service.decline(user_id, int(raw_id)) else "Already handled", None
    if action == "a":
        result = plan_service.accept(user_id, int(raw_id))
        if not result:
            return "Already added, or replaced by a newer plan", None
        if "redraft" not in result:
            return f"Added {result['added']}" if result["added"] else "Updated", _undo_keyboard(batch)
        cards = result["redraft"].get("_ui", [])
        for card in cards:
            send_message(tap["chat_id"], "Your week changed since then, so here's a new version.\n\n" + card["card"], reply_markup=card["keyboard"])
        return "Your week changed since then, nothing was changed" if cards else result["redraft"]["status"], None
    if action == "d":
        todo = todo_service.get_todo(user_id, int(raw_id))
        if not todo or todo["status"] not in todo_service.OPEN_STATUSES:
            return "That one is already closed", rest
        todo_service.update_todo(user_id, todo["id"], status="cancelled")
        return "Dropped", {"inline_keyboard": others + _undo_keyboard(batch)["inline_keyboard"]}
    if action == "m":
        todo = todo_service.get_todo(user_id, int(raw_id))
        if not todo or todo["status"] not in todo_service.OPEN_STATUSES:
            return "That one is already closed", rest
        moved = plan_service.move_session(user_id, int(raw_id), datetime.strptime(more, "%Y%m%d%H%M"))
        if not moved:
            return "That time isn't free any more", rest
        return f"Moved to {todo_service.due_label(moved)}", {"inline_keyboard": others + _undo_keyboard(batch)["inline_keyboard"]}
    return "That button no longer works", KEEP
