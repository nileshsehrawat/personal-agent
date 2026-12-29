"""The user's todos as a calendar their iPhone subscribes to. Read only there; changes are made by telling the bot.

The address holds a long random token, and whoever has it can read the titles and times, so it is only given in the
private chat, kept out of the logs, and replaced by /calendar reset. Notes are left out: they can hold logs and links."""
import html
import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional

import icalendar

from app.config import PUBLIC_URL, TIMEZONE, now_local
from app.dates import DAY_NAMES
from app.db_service import tx
from app.planner import EVENT_MIN
from app.services import schedule_service, todo_service

TASK_MIN = 30               # how long a todo with only a time is drawn
KEEP_DONE = timedelta(days=14)
PATH = "/calendar/"


class _HideToken(logging.Filter):
    def filter(self, record):
        record.args = tuple(PATH + "..." if isinstance(a, str) and a.startswith(PATH) else a for a in record.args or ()) \
            if isinstance(record.args, tuple) else record.args
        return True


def keep_out_of_logs() -> None:
    logging.getLogger("uvicorn.access").addFilter(_HideToken())


# --- the address ---------------------------------------------------------------------

def page_url(user_id: int, new: bool = False) -> str:
    """The page that offers to subscribe. new: the old address stops working."""
    with tx() as cur:
        cur.execute("""UPDATE users SET calendar_seen_at = CASE WHEN %s THEN NULL ELSE calendar_seen_at END,
                       calendar_token = CASE WHEN %s OR calendar_token IS NULL THEN %s ELSE calendar_token END
                       WHERE id = %s RETURNING calendar_token""", (new, new, secrets.token_urlsafe(32), user_id))
        return f"{PUBLIC_URL}{PATH}{cur.fetchone()['calendar_token']}"


def seen_at(user_id: int) -> Optional[datetime]:
    """When a calendar app last asked for it."""
    with tx() as cur:
        cur.execute("SELECT calendar_seen_at FROM users WHERE id = %s", (user_id,))
        return cur.fetchone()["calendar_seen_at"]


def owner(token: str, fetched: bool = False) -> Optional[int]:
    with tx() as cur:
        if fetched:
            cur.execute("UPDATE users SET calendar_seen_at = %s WHERE calendar_token = %s RETURNING id", (now_local(), token))
        else:
            cur.execute("SELECT id FROM users WHERE calendar_token = %s", (token,))
        row = cur.fetchone()
    return row and row["id"]


def page(token: str) -> str:
    link = html.escape(f"{PUBLIC_URL}{PATH}{token}.ics".replace("https://", "webcal://", 1))
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="robots" content="noindex"><title>Ghost calendar</title>
<style>:root{{color-scheme:light dark}}body{{font:17px/1.5 -apple-system,sans-serif;max-width:28rem;margin:3rem auto;padding:0 1rem}}
a{{display:block;text-align:center;padding:.8rem;border-radius:.8rem;background:#0a66d8;color:#fff;text-decoration:none}}
code{{display:block;overflow-wrap:anywhere;user-select:all;-webkit-user-select:all}}</style>
<h1>Your todos in Calendar</h1><p><a href="{link}">Subscribe on this iPhone</a></p>
<p>Nothing happens? Open this page in Safari and tap it again. Or in the Calendar app, tap Calendars, Add Calendar,
Add Subscription Calendar, and paste this:</p><p><code>{link}</code></p>
<p>Keep this address to yourself. Whoever has it can see your todo titles and times.</p></html>"""


# --- the calendar ----------------------------------------------------------------------

def build(user_id: int) -> bytes:
    """Everything open with a date, what was finished in the last two weeks, and repeating chores."""
    calendar = icalendar.Calendar()
    for name, value in (("prodid", "-//personal-agent//EN"), ("version", "2.0"), ("x-wr-calname", "Ghost"), ("x-published-ttl", "PT15M")):
        calendar.add(name, value)
    calendar.add("refresh-interval", timedelta(minutes=15), parameters={"value": "DURATION"})
    since = now_local() - KEEP_DONE
    rows = todo_service.find_todos(user_id, limit=todo_service.EVERYTHING)
    # An event that is over isn't open any more, but it still happened
    past = [t for t in todo_service.find_todos(user_id, status="all", kind="event", limit=todo_service.EVERYTHING)
            if t["status"] in todo_service.OPEN_STATUSES and t["due_date"] and since.date() <= t["due_date"]]
    done = [t for t in todo_service.find_todos(user_id, status="done", limit=todo_service.EVERYTHING) if t["completed_at"] >= since]
    for t in {t["id"]: t for t in rows + past + done}.values():
        if t["due_date"]:
            calendar.add_component(_todo(t))
    for s in schedule_service.list_schedules(user_id):
        if s["enabled"] and s["todo_title"] and s["next_run_at"]:
            calendar.add_component(_chore(s))
    calendar.add_missing_timezones()
    return calendar.to_ical()


def _event(uid: str, title: str, changed: datetime) -> icalendar.Event:
    event = icalendar.Event()
    event.add("uid", f"{uid}@personal-agent")
    event.add("dtstamp", changed.replace(tzinfo=TIMEZONE, microsecond=0))
    event.add("last-modified", changed.replace(tzinfo=TIMEZONE, microsecond=0))
    event.add("summary", title)
    return event


def _todo(t) -> icalendar.Event:
    done = t["status"] == "done"
    event = _event(f"todo-{t['id']}", ("✓ " if done else "") + t["title"], t["updated_at"])
    if t["due_time"]:
        start = datetime.combine(t["due_date"], t["due_time"], TIMEZONE)
        event.add("dtstart", start)
        event.add("dtend", start + timedelta(minutes=t["minutes"] or (EVENT_MIN if t["kind"] == "event" else TASK_MIN)))
    else:
        event.add("dtstart", t["due_date"])
        event.add("dtend", t["due_date"] + timedelta(days=1))
    if done or not t["due_time"] or (t["kind"] == "task" and not t["minutes"]):  # a ping takes no time
        event.add("transp", "TRANSPARENT")
    where = t["area"] + (f" / {t['project']}" if t["project"] else "")
    event.add("description", f"#{t['id']} · {todo_service.PRIORITY_LABELS[t['priority']]} · {where}")
    return event


def _chore(s) -> icalendar.Event:
    event = _event(f"chore-{s['id']}", s["todo_title"], s["created_at"])
    start = s["next_run_at"].replace(tzinfo=TIMEZONE)  # the copy for an earlier day is a todo of its own
    event.add("dtstart", start)
    event.add("dtend", start + timedelta(minutes=TASK_MIN))
    event.add("rrule", {"freq": "daily"} if s["days"] == "daily" else
              {"freq": "weekly", "byday": [d[:2].upper() for d in DAY_NAMES if d in s["days"].split(",")]})
    event.add("transp", "TRANSPARENT")
    return event
