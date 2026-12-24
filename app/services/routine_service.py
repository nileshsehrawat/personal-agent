"""The user's usual week (office, sleep, classes) and single dates that differ from it."""
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional

from app.dates import DAY_NAMES, parse_days, parse_time, runs_on
from app.db_service import tx

MAX_RANGE = 31


def _repair(start: time, end: time, kind: str) -> time:
    """'9 to 5:30' saved as 09:00-05:30 means 17:30. Sleep, night shifts and working till midnight or 2 cross midnight."""
    if kind == "sleep" or end > start or end.hour < 3:
        return end
    if end.hour < 12:
        later = end.replace(hour=end.hour + 12)
        if later > start and start.hour < 12:
            return later
    if kind == "work":  # a night shift
        return end
    raise ValueError("The end has to be after the start.")


def set_routine(user_id: int, name: str, kind: str, days: str, start: Optional[str] = None,
                end: Optional[str] = None) -> Dict[str, Any]:
    """Saves these hours for these days, replacing what was there. There is one set of work hours and one of sleep,
    whatever they are called; other things go by name. days 'none' removes it."""
    name = name.strip()[:60]
    with tx() as cur:
        cur.execute("""SELECT * FROM routine WHERE user_id = %s AND (lower(name) = lower(%s) OR (kind = %s AND kind <> 'other'))
                       FOR UPDATE""", (user_id, name, kind))
        rows = cur.fetchall()
        if days.strip().lower() == "none":
            cur.execute("DELETE FROM routine WHERE id = ANY(%s)", ([r["id"] for r in rows],))
            return {"removed": name, "found": bool(rows)}
        s, e = parse_time(start), parse_time(end)
        if not s or not e:
            raise ValueError("Start and end times are needed.")
        e, days = _repair(s, e, kind), parse_days(days)
        for row in rows:
            left = [d for i, d in enumerate(DAY_NAMES) if _on(row["days"], i) and not _on(days, i)]
            if left:
                cur.execute("UPDATE routine SET days = %s WHERE id = %s", (",".join(left), row["id"]))
            else:
                cur.execute("DELETE FROM routine WHERE id = %s", (row["id"],))
        cur.execute(
            "INSERT INTO routine (user_id, name, kind, days, start_time, end_time) VALUES (%s, %s, %s, %s, %s, %s)",
            (user_id, name, kind, days, s, e),
        )
    return {"name": name, "days": days, "start": f"{s:%H:%M}", "end": f"{e:%H:%M}"}


def _on(days: str, index: int) -> bool:
    return days == "daily" or DAY_NAMES[index] in days.split(",")


def list_routine(user_id: int) -> List[Dict[str, Any]]:
    with tx() as cur:
        cur.execute("SELECT * FROM routine WHERE user_id = %s ORDER BY kind, start_time", (user_id,))
        return cur.fetchall()


def set_day(user_id: int, first: date, last: date, type: str, start: Optional[str], end: Optional[str],
            now: datetime) -> List[date]:
    """
    type: off (no work), half_day, hours (other work hours), away (trip or sick) or normal (clears it).
    Returns the dates changed.
    """
    if last < first or first < now.date():
        raise ValueError("That day has already passed.")
    if (last - first).days >= MAX_RANGE:
        raise ValueError(f"At most {MAX_RANGE} days at once.")
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    s, e = parse_time(start), parse_time(end)
    routine = list_routine(user_id)
    rows = []
    for day in days:
        work = [r for r in routine if r["kind"] == "work" and runs_on(r["days"], day)]
        if type in ("off", "away"):
            rows.append((day, type, None, None))
        elif type == "half_day":
            if not work:
                raise ValueError("I don't have office hours for that day, so I need the hours for a half day.")
            a, b = min(r["start_time"] for r in work), max(r["end_time"] for r in work)
            middle = datetime.combine(day, a) + (datetime.combine(day, b) - datetime.combine(day, a)) / 2
            # "Half day from 1:30" ends at the usual time, "half day till 1" starts at it
            if e and e <= (s or a):  # "half day till 1"
                e = _repair(s or a, e.replace(hour=e.hour + 12) if e.hour < 12 else e, "work")
            rows.append((day, "hours", s or a, e or (b if s else middle.time().replace(second=0, microsecond=0))))
        elif type == "hours":
            a = s or (min(r["start_time"] for r in work) if work else None)
            b = e or (max(r["end_time"] for r in work) if work else None)
            if not a or not b:
                raise ValueError("Start and end times are needed.")
            rows.append((day, "hours", a, _repair(a, b, "work")))
    with tx() as cur:
        cur.execute("DELETE FROM day_exceptions WHERE user_id = %s AND day = ANY(%s)", (user_id, days))
        for day, kind, a, b in rows:
            cur.execute(
                "INSERT INTO day_exceptions (user_id, day, kind, start_time, end_time) VALUES (%s, %s, %s, %s, %s)",
                (user_id, day, kind, a, b),
            )
    return days
