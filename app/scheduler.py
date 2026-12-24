"""Sends due reminders and scheduled messages.

An external cron calls /cron/tick every 10 minutes, which also keeps the server awake.
Between ticks, arm() sets one in-process timer for the next item due soon, so messages
go out on time without polling the database."""
import logging
import threading
from datetime import timedelta
from typing import Optional

from app.agent import run_agent
from app.cards import card_list, expand_cards, listed_ids, todo_card
from app.config import now_local
from app.services import schedule_service, todo_service
from app.telegram_service import checklist_keyboard, send_message, todo_keyboard

logger = logging.getLogger(__name__)

# Longer than the cron interval, so the next tick always overlaps the timer
ARM_WINDOW = timedelta(minutes=15)

_timer: Optional[threading.Timer] = None
_timer_lock = threading.Lock()


def _reminder_text(todo) -> str:
    text = f"{todo['nudge']}\n\n" if todo["nudge"] else ""
    return text + todo_card(todo) + (f"\n\n{todo['notes'][:500]}" if todo["notes"] else "")


def _remind(todo, chat_id) -> bool:
    """Sends one reminder, once. If Telegram doesn't take it, the next tick tries again."""
    if not todo_service.claim_reminder(todo["id"]):
        return False
    if send_message(chat_id, _reminder_text(todo), reply_markup=todo_keyboard(todo)):
        return True
    logger.error(f"Reminder for todo {todo['id']} not delivered, will retry")
    todo_service.release_reminder(todo["id"])
    return False


def send_due_reminders() -> int:
    return sum(_remind(todo, todo["telegram_id"]) for todo in todo_service.due_for_reminder())


def _today_checklist(user_id: int):
    return checklist_keyboard(todo_service.actionable_todos(user_id), now_local().date())


def run_due_schedules() -> int:
    ran = 0
    for s in schedule_service.claim_due_schedules():
        try:
            if s["todo_title"]:  # a repeating chore: no AI call needed
                todo = todo_service.repeat_todo(s["user_id"], s["todo_title"], s["time_of_day"], s["instruction"])
                ran += _remind(todo, s["telegram_id"])
                continue
            if s["checklist"]:
                todos = todo_service.actionable_todos(s["user_id"])
                if todos:  # nothing open means nothing to say
                    ran += send_message(s["telegram_id"], f"{s['instruction']}\n\n{card_list(todos)}",
                                        reply_markup=checklist_keyboard(todos, now_local().date()))
                continue
            text = run_agent(f"{s['name']}: {s['instruction']}", s["user_id"], scheduled=True)
            text = expand_cards(text, todo_service.get_todos(s["user_id"], listed_ids(text)))
            markup = _today_checklist(s["user_id"]) if s["todo_buttons"] else None
            send_message(s["telegram_id"], text, reply_markup=markup)
            ran += 1
        except Exception:
            logger.exception(f"Schedule {s['id']} failed")
    return ran


def arm() -> None:
    """Sets the timer for the next reminder or schedule if it is due before the next cron tick."""
    global _timer
    try:
        now = now_local()
        upcoming = [t for t in (todo_service.next_reminder_at(), schedule_service.next_schedule_at()) if t]
        with _timer_lock:
            if _timer:
                _timer.cancel()
                _timer = None
            if upcoming and min(upcoming) - now <= ARM_WINDOW:
                # Half a second past the minute so the due check sees it as due
                delay = max(0.0, (min(upcoming) - now).total_seconds()) + 0.5
                _timer = threading.Timer(delay, tick)
                _timer.daemon = True
                _timer.start()
    except Exception:
        logger.exception("Could not arm the reminder timer")


def tick():
    try:
        reminders = send_due_reminders()
        schedules = run_due_schedules()
        if reminders or schedules:
            logger.info(f"Tick: {reminders} reminders, {schedules} scheduled messages")
    except Exception:
        logger.exception("Tick failed")
    finally:
        arm()
