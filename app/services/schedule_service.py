"""Scheduled messages. Each has a time, the days it runs, and an instruction the agent follows at
that time. next_run_at is when it is next due; it moves on only after the message was delivered."""
from datetime import datetime, time, timedelta
from typing import Any, Dict, List, Optional

from app.config import ALLOWED_CHAT_IDS, now_local
from app.dates import parse_days, parse_time, runs_on
from app.db_service import tx

EDITABLE_FIELDS = {"name", "time_of_day", "days", "instruction", "todo_buttons", "enabled", "todo_title", "checklist"}
MAX_SCHEDULES = 30
# A schedule missed by more than this (server asleep, outage) is skipped until its next day.
MAX_LATE = timedelta(hours=3)
LEASE = timedelta(minutes=5)  # an AI brief can wait out rate limits, so longer than for reminders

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
        "name": "Morning question",
        "time_of_day": "09:00",
        "days": "daily",
        "instruction": "Ask me what I need to get done today.",
        "ask": "day",
    },
    {
        "name": "Week ahead",
        "time_of_day": "19:00",
        "days": "sun",
        "instruction": "Ask me what I want to get done next week and how much time I have.",
        "ask": "week",
    },
]


def next_run(days: str, at: time, after: datetime) -> datetime:
    """The first moment later than `after` on one of these days."""
    for n in range(8):
        day = after.date() + timedelta(days=n)
        moment = datetime.combine(day, at)
        if moment > after and runs_on(days, day):
            return moment
    raise ValueError(f"No day matches {days!r}")


def to_public(s: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": s["id"],
        "name": s["name"],
        "time": s["time_of_day"].strftime("%H:%M"),
        "days": s["days"],
        "next": f"{s['next_run_at']:%a %d %b %H:%M}" if s["enabled"] and s["next_run_at"] else None,
        "instruction": s["instruction"],
        "todo_title": s["todo_title"],
        "checklist": s["checklist"],
        "todo_buttons": s["todo_buttons"],
        "enabled": s["enabled"],
    }


def list_schedules(user_id: int) -> List[Dict[str, Any]]:
    with tx() as cur:
        cur.execute("SELECT * FROM schedules WHERE user_id = %s ORDER BY time_of_day", (user_id,))
        return cur.fetchall()


def add_schedule(user_id: int, name: str, time_of_day: str, instruction: str, days: str = "daily",
                 todo_buttons: bool = False, todo_title: Optional[str] = None, checklist: bool = False,
                 ask: Optional[str] = None) -> Dict[str, Any]:
    at, days = parse_time(time_of_day), parse_days(days)
    if at is None:
        raise ValueError("A scheduled message needs a time.")
    with tx() as cur:
        cur.execute("SELECT count(*) AS n FROM schedules WHERE user_id = %s", (user_id,))
        if cur.fetchone()["n"] >= MAX_SCHEDULES:
            raise ValueError(f"There are already {MAX_SCHEDULES} scheduled messages. Delete one first.")
        cur.execute(
            """INSERT INTO schedules (user_id, name, time_of_day, days, instruction, todo_buttons, todo_title, checklist, ask, next_run_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (user_id, name.strip()[:100], at, days, instruction.strip()[:2000], todo_buttons,
             (todo_title or "").strip()[:300] or None, checklist, ask, next_run(days, at, now_local())),
        )
        return cur.fetchone()


def update_schedule(user_id: int, schedule_id: int, **changes) -> Optional[Dict[str, Any]]:
    values = {k: v for k, v in changes.items() if k in EDITABLE_FIELDS and v is not None}
    if "time_of_day" in values:
        values["time_of_day"] = parse_time(values["time_of_day"])
        if values["time_of_day"] is None:
            raise ValueError("A scheduled message needs a time.")
    if "days" in values:
        values["days"] = parse_days(values["days"])
    if "todo_title" in values:
        values["todo_title"] = values["todo_title"] or None
    with tx() as cur:
        cur.execute("SELECT * FROM schedules WHERE id = %s AND user_id = %s FOR UPDATE", (schedule_id, user_id))
        row = cur.fetchone()
        if not row or not values:
            return row
        if row["ask"] == "mail" and values.get("instruction", row["instruction"]) != row["instruction"]:
            raise ValueError("The mail check always shows new important mail. Its time, days and name can change, what it shows is taught with the buttons under it.")
        if row["ask"] and values.get("instruction", row["instruction"]) != row["instruction"]:
            values["ask"] = None  # it should say something else now, which the agent writes
        if {"time_of_day", "days", "enabled"} & values.keys():
            values["next_run_at"] = next_run(values.get("days", row["days"]),
                                             values.get("time_of_day", row["time_of_day"]), now_local())
            values["claimed_until"] = None
        cur.execute(
            f"UPDATE schedules SET {', '.join(f'{k} = %s' for k in values)} WHERE id = %s RETURNING *",
            (*values.values(), schedule_id),
        )
        return cur.fetchone()


def delete_schedule(user_id: int, schedule_id: int) -> bool:
    with tx() as cur:
        cur.execute("DELETE FROM schedules WHERE id = %s AND user_id = %s", (schedule_id, user_id))
        return cur.rowcount > 0


def seed_defaults(user_id: int) -> None:
    for s in DEFAULT_SCHEDULES:
        add_schedule(user_id, **s)


# --- delivery ------------------------------------------------------------------

def claim_due(chores: bool) -> Optional[Dict[str, Any]]:
    """
    chores: whether to look at repeating chores or at messages.
    Takes one due schedule, with the user's chat ID, on a short lease. If the server dies before
    finish() is called, the lease runs out and it is sent on a later tick. Very late ones are skipped.
    """
    now = now_local()
    with tx() as cur:
        cur.execute("SELECT * FROM schedules WHERE enabled AND next_run_at < %s FOR UPDATE SKIP LOCKED", (now - MAX_LATE,))
        for s in cur.fetchall():
            cur.execute("UPDATE schedules SET next_run_at = %s, claimed_until = NULL WHERE id = %s",
                        (next_run(s["days"], s["time_of_day"], now), s["id"]))
        cur.execute(
            """UPDATE schedules s SET claimed_until = %s FROM users u
               WHERE u.id = s.user_id AND s.id = (
                   SELECT x.id FROM schedules x JOIN users v ON v.id = x.user_id
                   WHERE x.enabled AND x.next_run_at <= %s AND (x.claimed_until IS NULL OR x.claimed_until < %s)
                     AND v.telegram_id = ANY(%s) AND (x.todo_title IS NOT NULL) = %s
                   ORDER BY x.next_run_at LIMIT 1 FOR UPDATE OF x SKIP LOCKED)
               RETURNING s.*, u.telegram_id""",
            (now + LEASE, now, now, list(ALLOWED_CHAT_IDS), chores),
        )
        return cur.fetchone()


def finish(schedule: Dict[str, Any]) -> None:
    """Delivered, or nothing to say: move on to the next run, unless it was edited meanwhile."""
    with tx() as cur:
        cur.execute(
            "UPDATE schedules SET next_run_at = %s, claimed_until = NULL WHERE id = %s AND next_run_at = %s",
            (next_run(schedule["days"], schedule["time_of_day"], now_local()), schedule["id"], schedule["next_run_at"]),
        )


def next_due_at() -> Optional[datetime]:
    """The earliest moment a schedule is due, which may be in the past. Leased ones count from the end of the lease."""
    with tx() as cur:
        cur.execute(
            """SELECT min(GREATEST(s.next_run_at, COALESCE(s.claimed_until, s.next_run_at))) AS at
               FROM schedules s JOIN users u ON u.id = s.user_id WHERE s.enabled AND u.telegram_id = ANY(%s)""",
            (list(ALLOWED_CHAT_IDS),),
        )
        return cur.fetchone()["at"]
