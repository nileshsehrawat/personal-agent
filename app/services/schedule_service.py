"""Scheduled messages. Each schedule holds a time, the days it runs, and an instruction
the agent follows at that time. Users change all three by asking in chat."""
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional

from psycopg2.extras import RealDictCursor

from app.config import now_local
from app.db_service import get_connection

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
EDITABLE_FIELDS = {"name", "time_of_day", "days", "instruction", "todo_buttons", "enabled", "todo_title", "checklist"}
# A schedule missed by more than this (server asleep, outage) is skipped for the day.
MAX_LATE = timedelta(hours=3)

# Catches todos with no time, which get no reminder of their own. Sent only if something is still open.
EVENING_CHECK = {
    "name": "Evening check",
    "time_of_day": "21:00",
    "days": "daily",
    "instruction": "Still open today. Tap whatever you got done.",
    "checklist": True,
}

DEFAULT_SCHEDULES = [
    EVENING_CHECK,
    {
        "name": "Morning brief",
        "time_of_day": "09:00",
        "days": "daily",
        "instruction": (
            "Send my morning brief. List overdue todos first, then todos due today and urgent ones, "
            "grouped by area. End with one line counting the open todos due later this week. "
            "Mention any events today. Keep it short."
        ),
        "todo_buttons": True,
    },
    {
        "name": "Weekly review",
        "time_of_day": "19:00",
        "days": "sun",
        "instruction": (
            "Send my weekly review. List the todos I completed this week grouped by area, "
            "then the open todos that slipped past their due date, then what is due next week. Keep it short."
        ),
        "todo_buttons": True,
    },
]


def normalize_days(days: Optional[str]) -> str:
    """'daily', 'weekdays', 'weekends' or a comma list like 'mon,wed,fri'."""
    days = (days or "daily").strip().lower().replace(" ", "")
    if days in ("daily", "everyday", "all"):
        return "daily"
    if days == "weekdays":
        return "mon,tue,wed,thu,fri"
    if days == "weekends":
        return "sat,sun"
    parts = [d[:3] for d in days.split(",") if d[:3] in DAY_NAMES]
    if not parts:
        raise ValueError(f"Unrecognised days: {days!r}. Use daily, weekdays, weekends or e.g. mon,wed,fri.")
    return ",".join(sorted(set(parts), key=DAY_NAMES.index))


def runs_on(days: str, day: date) -> bool:
    return days == "daily" or DAY_NAMES[day.weekday()] in days.split(",")


def _parse_time(value) -> time:
    if isinstance(value, time):
        return value
    return datetime.strptime(str(value).strip()[:5], "%H:%M").time()


def to_public(s: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": s["id"],
        "name": s["name"],
        "time": s["time_of_day"].strftime("%H:%M"),
        "days": s["days"],
        "instruction": s["instruction"],
        "todo_buttons": s["todo_buttons"],
        "todo_title": s["todo_title"],
        "checklist": s["checklist"],
        "enabled": s["enabled"],
    }


def list_schedules(user_id: int) -> List[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    cursor.execute("SELECT * FROM schedules WHERE user_id = %s ORDER BY time_of_day", (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return rows


def add_schedule(user_id: int, name: str, time_of_day: str, instruction: str,
                 days: str = "daily", todo_buttons: bool = False,
                 todo_title: Optional[str] = None, checklist: bool = False) -> Dict[str, Any]:
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    t = _parse_time(time_of_day)
    now = now_local()
    # Created after today's time has passed: start tomorrow instead of firing at once.
    last_run = now.date() if t <= now.time() else None
    cursor.execute(
        """INSERT INTO schedules (user_id, name, time_of_day, days, instruction, todo_buttons, last_run_on, todo_title, checklist)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (user_id, name, t, normalize_days(days), instruction, todo_buttons, last_run, todo_title or None, checklist),
    )
    row = cursor.fetchone()
    conn.commit()
    conn.close()
    return row


def update_schedule(user_id: int, schedule_id: int, **changes) -> Optional[Dict[str, Any]]:
    values = {}
    for k, v in changes.items():
        if k not in EDITABLE_FIELDS or v is None:
            continue
        if k == "time_of_day":
            values[k] = _parse_time(v)
        elif k == "days":
            values[k] = normalize_days(v)
        elif k == "todo_title":
            values[k] = v or None
        else:
            values[k] = v
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    if "time_of_day" in values and values["time_of_day"] <= now_local().time():
        values["last_run_on"] = now_local().date()  # new time already passed today
    if values:
        sets = ", ".join(f"{k} = %s" for k in values)
        cursor.execute(
            f"UPDATE schedules SET {sets} WHERE id = %s AND user_id = %s RETURNING *",
            (*values.values(), schedule_id, user_id),
        )
    else:
        cursor.execute("SELECT * FROM schedules WHERE id = %s AND user_id = %s", (schedule_id, user_id))
    row = cursor.fetchone()
    conn.commit()
    conn.close()
    return row


def delete_schedule(user_id: int, schedule_id: int) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM schedules WHERE id = %s AND user_id = %s", (schedule_id, user_id))
    ok = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return ok


def seed_defaults(user_id: int) -> None:
    for s in DEFAULT_SCHEDULES:
        add_schedule(user_id, **s)


def claim_due_schedules() -> List[Dict[str, Any]]:
    """
    Returns schedules due now, each marked as run for today first so overlapping ticks
    cannot send it twice. Schedules missed by more than MAX_LATE are marked and skipped.
    """
    now = now_local()
    today = now.date()
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    cursor.execute(
        """SELECT s.*, u.telegram_id FROM schedules s JOIN users u ON u.id = s.user_id
           WHERE s.enabled AND s.time_of_day <= %s AND (s.last_run_on IS NULL OR s.last_run_on < %s)""",
        (now.time(), today),
    )
    due = []
    for s in cursor.fetchall():
        if not runs_on(s["days"], today):
            continue
        cursor.execute(
            "UPDATE schedules SET last_run_on = %s WHERE id = %s AND (last_run_on IS NULL OR last_run_on < %s) RETURNING id",
            (today, s["id"], today),
        )
        if cursor.fetchone() and now - datetime.combine(today, s["time_of_day"]) <= MAX_LATE:
            due.append(s)
    conn.commit()
    conn.close()
    return due


def next_schedule_at() -> Optional[datetime]:
    """The next schedule still to run today, if any."""
    now = now_local()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """SELECT time_of_day, days FROM schedules
           WHERE enabled AND time_of_day > %s AND (last_run_on IS NULL OR last_run_on < %s)""",
        (now.time(), now.date()),
    )
    times = [t for t, days in cursor.fetchall() if runs_on(days, now.date())]
    conn.close()
    return datetime.combine(now.date(), min(times)) if times else None
