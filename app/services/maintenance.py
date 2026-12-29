"""Deletes what is no longer needed, so the free database stays small and old personal text goes away."""
from datetime import timedelta

from app.config import now_local
from app.dates import monday_of
from app.db_service import tx
from app.services import mail_service
from app.services.schedule_service import next_run

KEEP_EVENTS, KEEP_INBOX, KEEP_CHAT = timedelta(days=7), timedelta(days=3), timedelta(days=60)


def cleanup() -> None:
    now = now_local()
    with tx() as cur:
        cur.execute("DELETE FROM todo_events WHERE created_at < %s", (now - KEEP_EVENTS,))
        cur.execute("DELETE FROM inbox WHERE done_at < %s", (now - KEEP_INBOX,))
        cur.execute("DELETE FROM plan_drafts WHERE monday < %s", (monday_of(now.date()),))
        # A session missed last week can't be made up any more, so it shouldn't stay overdue for ever
        cur.execute("""UPDATE todos SET status = 'cancelled', completed_at = %s, updated_at = %s
                       WHERE habit_id IS NOT NULL AND status IN ('todo', 'doing') AND due_date < %s""", (now, now, monday_of(now.date())))
        mail_service.cleanup(cur, now)
        # Only messages the summary already covers
        cur.execute(
            """DELETE FROM chat_history c USING users u
               WHERE u.id = c.user_id AND c.id <= u.digested_id AND c.created_at < LOCALTIMESTAMP - %s""",
            (KEEP_CHAT,),
        )


def fill_missing() -> None:
    """During a deploy the old version runs next to the new one for a minute. What it saves then has no times to send at."""
    now = now_local()
    with tx() as cur:
        cur.execute("""UPDATE todos SET remind_at = due_date + due_time - remind_before * interval '1 minute'
                       WHERE status IN ('todo', 'doing') AND remind_at IS NULL AND reminded_at IS NULL AND due_date + due_time > %s""", (now,))
        cur.execute("SELECT * FROM schedules WHERE next_run_at IS NULL")
        for s in cur.fetchall():
            cur.execute("UPDATE schedules SET next_run_at = %s WHERE id = %s", (next_run(s["days"], s["time_of_day"], now), s["id"]))
