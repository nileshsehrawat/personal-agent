"""Habits: something to keep up daily or weekly, or a weekly goal such as gym 4 times.

A habit that only exists as a goal has frequency 'goal'. The target can differ per week, see goal_weeks
in db_service.py; target() is the one place that decides which applies.

A habit counts as done on a day if it was logged, or if one of its planned sessions
(a todo with habit_id) was completed. A session ticked off late counts for the day it was planned. Both are read here, so they can't disagree."""
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set

from app.config import now_local
from app.dates import monday_of
from app.db_service import tx

FREQUENCIES = ("daily", "weekly")

_DONE_DATES = """
    SELECT l.habit_id, l.logged_at AS day FROM habit_logs l JOIN habits h ON h.id = l.habit_id WHERE h.user_id = %(user)s
    UNION
    SELECT habit_id, LEAST(completed_at::date, due_date) FROM todos
    WHERE user_id = %(user)s AND habit_id IS NOT NULL AND status = 'done' AND completed_at IS NOT NULL
"""


def create_habit(user_id: int, name: str, frequency: Optional[str] = "daily") -> int:
    with tx() as cur:
        cur.execute("SELECT id FROM habits WHERE user_id = %s AND lower(name) = lower(%s)", (user_id, name.strip()[:100]))
        existing = cur.fetchone()
        if existing:
            cur.execute("UPDATE habits SET frequency = %s WHERE id = %s AND frequency = 'goal'",
                        (frequency if frequency in FREQUENCIES else "daily", existing["id"]))
            return existing["id"]
        cur.execute(
            "INSERT INTO habits (user_id, name, frequency) VALUES (%s, %s, %s) RETURNING id",
            (user_id, name.strip()[:100], frequency if frequency in FREQUENCIES else "daily"),
        )
        return cur.fetchone()["id"]


def log_habit(user_id: int, habit_id: int, day: Optional[date] = None) -> bool:
    """False if the habit is not the user's or is already logged that day."""
    with tx() as cur:
        cur.execute(
            """INSERT INTO habit_logs (habit_id, logged_at) SELECT id, %s FROM habits WHERE id = %s AND user_id = %s
               ON CONFLICT DO NOTHING RETURNING id""",
            (day or now_local().date(), habit_id, user_id),
        )
        return cur.fetchone() is not None


def unlog_habit(user_id: int, habit_id: int, day: date) -> bool:
    with tx() as cur:
        cur.execute("DELETE FROM habit_logs l USING habits h WHERE h.id = l.habit_id AND h.id = %s AND h.user_id = %s AND l.logged_at = %s",
                    (habit_id, user_id, day))
        return cur.rowcount > 0


def delete_habit(user_id: int, habit_id: int) -> Optional[str]:
    """Its name, or None if there is no such habit. Its todos stay, without the link."""
    with tx() as cur:
        cur.execute("DELETE FROM habit_logs l USING habits h WHERE h.id = l.habit_id AND h.id = %s AND h.user_id = %s", (habit_id, user_id))
        cur.execute("DELETE FROM habits WHERE id = %s AND user_id = %s RETURNING name", (habit_id, user_id))
        row = cur.fetchone()
    return row and row["name"]


def get_habit(user_id: int, habit_id: int) -> Optional[Dict[str, Any]]:
    return next((h for h in list_habits(user_id) if h["id"] == habit_id), None)


def done_dates(user_id: int) -> Dict[int, Set[date]]:
    with tx() as cur:
        cur.execute(_DONE_DATES, {"user": user_id})
        found: Dict[int, Set[date]] = {}
        for r in cur.fetchall():
            found.setdefault(r["habit_id"], set()).add(r["day"])
    return found


def list_habits(user_id: int) -> List[Dict[str, Any]]:
    """Habits with 'streak', 'weeks' (their goal_weeks rows by Monday), 'target' for this week (None: no goal) and 'done_this_week'."""
    with tx() as cur:
        cur.execute("SELECT * FROM habits WHERE user_id = %s ORDER BY id", (user_id,))
        habits = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT w.* FROM goal_weeks w JOIN habits h ON h.id = w.habit_id WHERE h.user_id = %s", (user_id,))
        weeks: Dict[int, Dict[date, Any]] = {}
        for w in cur.fetchall():
            weeks.setdefault(w["habit_id"], {})[w["monday"]] = w
    done = done_dates(user_id) if habits else {}
    today = now_local().date()
    for h in habits:
        days = done.get(h["id"], set())
        h["streak"] = streak(days, h["frequency"], today)
        h["weeks"] = weeks.get(h["id"], {})
        h["target"] = target(h, monday_of(today))
        h["done_this_week"] = len({d for d in days if monday_of(d) == monday_of(today)})
    return habits


def target(habit: Dict[str, Any], monday: date) -> Optional[int]:
    """Sessions agreed for that week. 0: the week is skipped. None: there is no goal then."""
    if monday in habit["weeks"]:
        return habit["weeks"][monday]["target"]
    return habit["per_week"] if habit["per_week"] and monday_of(habit["goal_from"]) <= monday else None


def only_days(habit: Dict[str, Any], monday: date) -> Optional[str]:
    """The days it may be planned on in that week. None: any."""
    named = habit["weeks"].get(monday, {}).get("only_days") or habit["only_days"]
    return None if named == "daily" else named


def streak(days: Set[date], frequency: str, today: date) -> int:
    """Days or weeks in a row, ending now, or one step back if the current day or week is not done yet."""
    weekly = frequency != "daily"
    step = timedelta(days=7 if weekly else 1)
    marks = {monday_of(d) for d in days} if weekly else days
    at = monday_of(today) if weekly else today
    if at not in marks:
        at -= step
    count = 0
    while at in marks:
        count += 1
        at -= step
    return count
