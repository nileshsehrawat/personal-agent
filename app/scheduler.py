"""Work done on each /cron/tick: due-time reminders and scheduled messages.
An external cron service calls the tick; nothing here runs on its own timer."""
import logging

from app.agent import run_agent
from app.services import schedule_service, todo_service
from app.telegram_service import send_message, todo_keyboard

logger = logging.getLogger(__name__)

REMINDER_LEAD_MINUTES = 30


def send_due_reminders() -> int:
    sent = 0
    for todo in todo_service.due_for_reminder(REMINDER_LEAD_MINUTES):
        if not todo_service.claim_reminder(todo["id"]):
            continue
        label = todo_service.due_label(todo)
        where = todo["area"] + (f"/{todo['project']}" if todo["project"] else "")
        send_message(
            todo["telegram_id"],
            f"Reminder: *{todo['title']}* ({label}) [{where}]",
            reply_markup=todo_keyboard([todo]),
        )
        sent += 1
    return sent


def run_due_schedules() -> int:
    ran = 0
    for s in schedule_service.claim_due_schedules():
        try:
            text = run_agent(
                f"[Scheduled message: {s['name']}] {s['instruction']}",
                s["user_id"],
                save_user_message=False,
            )
            markup = todo_keyboard(todo_service.actionable_todos(s["user_id"])) if s["todo_buttons"] else None
            send_message(s["telegram_id"], text, reply_markup=markup)
            ran += 1
        except Exception:
            logger.exception(f"Schedule {s['id']} failed")
    return ran


def tick():
    try:
        reminders = send_due_reminders()
        schedules = run_due_schedules()
        if reminders or schedules:
            logger.info(f"Tick: {reminders} reminders, {schedules} scheduled messages")
    except Exception:
        logger.exception("Tick failed")
