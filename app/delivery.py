"""Sends due reminders and scheduled messages.

Each is taken on a short lease, sent, and only then marked as sent, so a crash or a failed send
delays a message instead of losing it. tick() runs from the keep-alive loop and the external cron.
In between, arm() sets one timer for the next item, so messages go out on time without polling."""
import logging
import threading
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from app import checkin, mail
from app.agent import AgentFailed, run_agent
from app.cards import card_list, expand_cards, listed_ids, page, todo_card
from app.config import now_local
from app.formatting import literal
from app.logs import log_failure
from app.services import chat_history_service, mail_service, maintenance, plan_service, schedule_service, todo_service
from app.telegram_service import checklist_keyboard, send_message, todo_keyboard, with_stop

logger = logging.getLogger(__name__)

# Longer than two rounds of the 10-minute loops, so the timer always covers the gap between them
ARM_WINDOW = timedelta(minutes=30)
RETRY_SECONDS = 60       # for something overdue that could not be sent
JUST_DUE = timedelta(seconds=5)
MIN_ROUND = timedelta(minutes=8)  # the cron and the keep-alive loop both call tick; one is enough, and lets Neon sleep
LATE = timedelta(minutes=15)

_timer: Optional[threading.Timer] = None
_timer_lock = threading.Lock()
_tick_lock = threading.Lock()
_last_round: Optional[datetime] = None
_last_cleanup = None
_written: Dict[Tuple[int, datetime], Tuple[str, str, List[int]]] = {}  # briefs waiting for a retry, so it needs no new AI call


# --- reminders -----------------------------------------------------------------

def reminder_text(todo) -> str:
    text = f"{todo['nudge']}\n\n" if todo["nudge"] else ""
    if now_local() - todo["remind_at"] > LATE:
        text = f"This was for {todo['remind_at']:%H:%M}, but I was offline.\n\n" + text
    return text + todo_card(todo) + (f"\n\n{literal(todo['notes'][:500])}" if todo["notes"] else "")


def _remind(todo) -> bool:
    if not send_message(todo["telegram_id"], reminder_text(todo), reply_markup=todo_keyboard(todo)):
        logger.error(f"Reminder for todo {todo['id']} not delivered, will retry")
        return False
    todo_service.reminder_sent(todo)
    # So "done" or "push it" right after a reminder has something to refer to
    chat_history_service.add_chat_message(todo["user_id"], "assistant", f"Reminder sent: #{todo['id']} {todo['title']}")
    return True


def send_due_reminders() -> int:
    sent = 0
    while True:
        todo = todo_service.claim_reminder()
        if not todo:
            return sent
        sent += _remind(todo)


# --- scheduled messages ----------------------------------------------------------

def run_due_schedules(chores: bool = False) -> int:
    """chores: only the repeating ones, which become reminders and need no AI. Otherwise only the messages."""
    sent = 0
    while True:
        schedule = schedule_service.claim_due(chores)
        if not schedule:
            return sent
        try:
            if _run(schedule):
                schedule_service.finish(schedule)
                sent += 1
            else:
                logger.error(f"Schedule {schedule['id']} not delivered, will retry")
        except Exception as e:
            log_failure(logger, f"Schedule {schedule['id']} failed", e)


def _run(s) -> bool:
    """True once the message is delivered, or there is nothing to say."""
    user_id, chat_id = s["user_id"], s["telegram_id"]
    if s["todo_title"]:  # a repeating chore: no AI call needed
        todo_service.repeat_todo(user_id, s["todo_title"], s["next_run_at"], s["instruction"])
        return True  # it is a due reminder now, sent next in this tick
    if s["ask"] == "mail":
        return not mail_service.is_connected(user_id) or _send_mail(user_id, chat_id)
    if s["ask"]:
        text = checkin.message(user_id, s["ask"], now_local())
        if not send_message(chat_id, text):
            return False
        chat_history_service.add_chat_message(user_id, "assistant", text)  # so the answer has a question to belong to
        return True
    todos, more = page(todo_service.actionable_todos(user_id), "/today")
    today = now_local().date()
    if s["checklist"]:
        return not todos or send_message(chat_id, f"{s['instruction']}\n\n{card_list(todos)}{more}",
                                         reply_markup=checklist_keyboard(todos, today))
    key = (s["id"], s["next_run_at"])
    if key not in _written:
        try:
            said = run_agent(f"{s['name']}: {s['instruction']}", user_id, scheduled=True)
            ids = listed_ids(said)
            text = expand_cards(said, todo_service.get_todos(user_id, ids))
            if s["todo_buttons"] and todos and not ids:  # it only mentioned them, and a button needs its todo above it
                ids = [t["id"] for t in todos]
                text += f"\n\n{card_list(todos)}{more}"
        except AgentFailed:
            # Better a plain list on time than an apology
            said = f"*{s['name']}*"
            ids = [t["id"] for t in todos]
            text = f"{said}\n\n" + (card_list(todos) + more if todos else "Nothing due today.")
        if now_local() - s["next_run_at"] > LATE:
            text = f"This was for {s['next_run_at']:%H:%M}, but I was offline.\n\n{text}"
        for old in [k for k in _written if k[0] == s["id"]]:
            del _written[old]
        _written[key] = said, text, ids
    said, text, ids = _written[key]
    listed = [t for t in todo_service.get_todos(user_id, ids) if t["kind"] == "task" and t["status"] in todo_service.OPEN_STATUSES]
    if not send_message(chat_id, text, reply_markup=with_stop(checklist_keyboard(listed, today) if s["todo_buttons"] else None, s["id"])):
        return False
    del _written[key]
    chat_history_service.add_chat_message(user_id, "assistant", said)
    return True


def _send_mail(user_id: int, chat_id: int) -> bool:
    text, keyboard, ids, counts = mail.message(user_id, again=False)
    if not send_message(chat_id, text, reply_markup=keyboard):
        return False  # what was read is stored, so the next try sends it without asking Google again
    mail_service.mark_shown(user_id, ids)
    # Without what the mails say: strangers write them, and the model reads the history
    chat_history_service.add_chat_message(user_id, "assistant", f"Mail check sent: {counts['shown']} worth a look, {counts['skipped']} skipped.")
    return True


def offer_next_week() -> None:
    for user_id, chat_id in plan_service.goal_users():
        for offer in plan_service.next_week_offers(user_id):
            if send_message(chat_id, "Next week's plan, if you're up for it.\n\n" + offer["card"], reply_markup=offer["keyboard"]):
                plan_service.offer_made(offer["habit_id"])
            else:
                plan_service.decline(user_id, offer["draft_id"])  # the next round makes a new one


# --- when --------------------------------------------------------------------------

def next_due_at() -> Optional[datetime]:
    return min((t for t in (todo_service.next_due_at(), schedule_service.next_due_at()) if t), default=None)


def arm() -> None:
    """Sets the timer for the next item if it is due before the regular rounds would surely catch it."""
    with _timer_lock:  # held for the query too, so an older answer can't replace a newer timer
        try:
            due, now = next_due_at(), now_local()
            # Half a second past the minute so the due check sees it as due
            delay = None if not due or due - now > ARM_WINDOW \
                else max(0.0, (due - now).total_seconds()) + 0.5 if due > now - JUST_DUE else RETRY_SECONDS
        except Exception as e:
            log_failure(logger, "Could not look up what is due", e)
            delay = RETRY_SECONDS
        _set_timer(delay)


def _set_timer(delay: Optional[float]) -> None:
    global _timer
    if _timer:
        _timer.cancel()
        _timer = None
    if delay is not None:
        _timer = threading.Timer(delay, tick)
        _timer.daemon = True
        _timer.start()


def tick(regular: bool = False) -> None:
    """Sends everything due. regular marks the 10-minute rounds, which skip if one ran just before."""
    global _last_round, _last_cleanup
    now = now_local()
    if regular:
        if _last_round and now - _last_round < MIN_ROUND:
            return
        _last_round = now
    # These don't wait for _tick_lock: a brief can take a minute to write. Their lease prevents doubles
    _step("Chores", lambda: run_due_schedules(chores=True))
    _step("Reminders", send_due_reminders)
    arm()
    with _tick_lock:
        if regular:
            _step("Repair", maintenance.fill_missing)
        _step("Schedules", run_due_schedules)
        if regular:
            _step("Weekly offers", offer_next_week)
            if _last_cleanup != now.date():
                _last_cleanup = now.date()
                _step("Cleanup", maintenance.cleanup)
    arm()


def _step(name: str, run) -> None:
    try:
        run()
    except Exception as e:
        log_failure(logger, f"{name} failed", e)
