"""Appointments copied from the user's iPhone calendar. The bot only reads them; app/calendar_feed.py brings them in."""
from dataclasses import astuple, dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional, Tuple

from psycopg2.extras import execute_values

from app.config import now_local
from app.db_service import tx
from app.planner import EVENT_MIN

STALE = timedelta(hours=24)
DAYS_AHEAD = 60  # how far events are copied


@dataclass(frozen=True)
class Event:
    title: str
    location: Optional[str]
    starts_at: datetime     # local, naive
    ends_at: datetime       # exclusive: an all-day event ends at the next midnight
    all_day: bool
    busy: bool              # False: shown, but it takes no time


def replace(user_id: int, feed: str, events: List[Event]) -> List[Event]:
    """Makes the feed's events exactly these. Returns the busy ones that take time they did not take before."""
    with tx() as cur:
        # The feed's row also makes two copies of the server, as during a deploy, take turns
        cur.execute("""INSERT INTO calendar_feeds (feed, user_id, added_at) VALUES (%s, %s, %s)
                       ON CONFLICT (feed) DO UPDATE SET user_id = EXCLUDED.user_id""", (feed, user_id, now_local()))
        cur.execute("SELECT starts_at, ends_at FROM calendar_events WHERE feed = %s AND busy", (feed,))
        before = {(r["starts_at"], r["ends_at"]) for r in cur.fetchall()}
        cur.execute("DELETE FROM calendar_events WHERE feed = %s", (feed,))
        if events:
            execute_values(cur, "INSERT INTO calendar_events (feed, title, location, starts_at, ends_at, all_day, busy) VALUES %s",
                           [(feed, *astuple(e)) for e in events])
        cur.execute("UPDATE calendar_feeds SET ok_at = %s WHERE feed = %s", (now_local(), feed))
    return [e for e in events if e.busy and (e.starts_at, e.ends_at) not in before]


def failed(user_id: int, feed: str) -> None:
    """Keeps what is stored. The row is what lets the user hear about a feed that never worked."""
    with tx() as cur:
        cur.execute("INSERT INTO calendar_feeds (feed, user_id, added_at) VALUES (%s, %s, %s) ON CONFLICT (feed) DO NOTHING",
                    (feed, user_id, now_local()))


def keep_only(feeds: List[str]) -> None:
    """Forgets calendars that are no longer connected, with their events."""
    with tx() as cur:
        cur.execute("DELETE FROM calendar_feeds WHERE NOT feed = ANY(%s)", (feeds,))


def is_connected(user_id: int) -> bool:
    with tx() as cur:
        cur.execute("SELECT 1 FROM calendar_feeds WHERE user_id = %s AND ok_at IS NOT NULL LIMIT 1", (user_id,))
        return bool(cur.fetchone())


def problem(user_id: int) -> Optional[str]:
    """A line for the user if a calendar has not come through for a day."""
    with tx() as cur:
        cur.execute("SELECT min(COALESCE(ok_at, added_at)) AS since, bool_or(ok_at IS NULL) AS never FROM calendar_feeds WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
    if not row["since"] or now_local() - row["since"] < STALE:
        return None
    return "I still can't read your calendar. Check its link." if row["never"] else \
        f"I haven't been able to update your calendar since {row['since']:%a %d %b %H:%M}, so it may be out of date."


def find(user_id: int, first: date, last: date) -> List[Dict[str, Any]]:
    """Events that touch these days, in order. The same appointment in two calendars counts once."""
    with tx() as cur:
        cur.execute(
            """SELECT DISTINCT ON (e.starts_at, e.ends_at, lower(e.title)) e.* FROM calendar_events e JOIN calendar_feeds f USING (feed)
               WHERE f.user_id = %s AND e.starts_at < %s AND (e.ends_at > %s OR e.starts_at >= %s)
               ORDER BY e.starts_at, e.ends_at, lower(e.title), e.busy DESC, e.id""",
            (user_id, *(datetime.combine(d, time()) for d in (last + timedelta(days=1), first, first))))
        return cur.fetchall()


def upcoming(user_id: int, days: int) -> List[Dict[str, Any]]:
    """From now to the end of the day that many days from today."""
    now = now_local()
    return [e for e in find(user_id, now.date(), now.date() + timedelta(days=days)) if span(e)[1] > now]


def span(event: Dict[str, Any]) -> Tuple[datetime, datetime]:
    start, end = event["starts_at"], event["ends_at"]
    return start, end if end > start else start + timedelta(minutes=EVENT_MIN)


def when(event: Dict[str, Any], day_first: bool = True) -> str:
    """'Wed 30 Dec 15:00-16:00', 'Wed 30 Dec to Fri 01 Jan, all day'"""
    start, end = event["starts_at"], event["ends_at"]
    if event["all_day"]:
        last = max(start, end - timedelta(days=1))
        return f"{start:%a %d %b}" + (f" to {last:%a %d %b}" if last > start else "") + ", all day"
    to = "" if end <= start else f"-{end:%H:%M}" if end - start < timedelta(days=1) else f" to {end:%a %d %b %H:%M}"
    return (f"{start:%a %d %b} " if day_first else "") + f"{start:%H:%M}{to}"
