"""Sends due reminders and scheduled messages.

An external cron calls /cron/tick every 10 minutes, which also keeps the server awake.
Between ticks, arm() sets one in-process timer for the next item due soon, so messages
go out on time without polling the database."""
import logging
import threading
from datetime import timedelta
from typing import Optional

from app.agent import run_agent
from app.config import now_local
from app.services import schedule_service, todo_service
from app.telegram_service import send_message, todo_keyboard

logger = logging.getLogger(__name__)

# Longer than the cron interval, so the next tick always overlaps the timer
ARM_WINDOW = timedelta(minutes=15)

_timer: Optional[threading.Timer] = None
_timer_lock = threading.Lock()


def send_due_reminders() -> int:
    sent = 0
    for todo in todo_service.due_for_reminder():
        if not todo_service.claim_reminder(todo["id"]):
            continue
        where = todo["area"] + (f"/{todo['project']}" if todo["project"] else "")
        text = f"*{todo['title']}*\n{todo['due_time'].strftime('%H:%M')} · {where}"
        if todo["notes"]:
            text += f"\n{todo['notes'][:500]}"
        # An event happens on its own, so there is nothing to tick off
        markup = todo_keyboard([todo]) if todo["kind"] == "task" else None
        send_message(todo["telegram_id"], text, reply_markup=markup)
        sent += 1
    return sent


def run_due_schedules() -> int:
    ran = 0
    for s in schedule_service.claim_due_schedules():
        try:
            text = run_agent(f"{s['name']}: {s['instruction']}", s["user_id"], scheduled=True)
            markup = todo_keyboard(todo_service.actionable_todos(s["user_id"])) if s["todo_buttons"] else None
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
