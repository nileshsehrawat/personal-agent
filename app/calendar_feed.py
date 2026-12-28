"""Copies the user's iCloud calendar into the database every 15 minutes while the server is awake.

iCloud gives each calendar that is shared as a "Public Calendar" a link to an iCal file. Anyone with
the link can read that calendar, so it is a secret: it never reaches the logs, the chat or the model.
Titles can be written by other people (invitations), so they are data, never instructions."""
import hashlib
import logging
import threading
import time
from datetime import date, datetime, timedelta
from itertools import islice
from typing import List, Optional
from urllib.parse import urljoin, urlsplit

import icalendar
import recurring_ical_events
import requests

from app.config import ALLOWED_CHAT_IDS, CALENDAR_ICS_URLS, TIMEZONE, now_local
from app.logs import log_failure
from app.services import calendar_service, chat_history_service, plan_service, user_service
from app.services.calendar_service import DAYS_AHEAD, Event
from app.telegram_service import send_message

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 900
MAX_BYTES, MAX_SECONDS, MAX_REDIRECTS = 5 * 1024 * 1024, 20, 3
MAX_EVENTS = 1000
MAX_TITLE, MAX_LOCATION = 120, 120
TOO_OFTEN = {"SECONDLY", "MINUTELY", "HOURLY"}  # no real appointment, and millions of them would fill the memory

status = "off"          # shown on GET /, so it names no calendar
_unsaid = set()         # days with a clash the user hasn't been told about


class BadFeed(Exception):
    """str() is safe to log."""


def clean_link(link: str) -> str:
    """iCloud's webcal:// link as https://. Only iCloud, so a wrong value can't make the server call something else."""
    parts = urlsplit(link.strip())
    if parts.scheme not in ("https", "webcal") or parts.username or parts.port not in (None, 443) \
            or not (parts.hostname or "").endswith(".icloud.com"):
        raise BadFeed("not an iCloud calendar link")
    return parts._replace(scheme="https").geturl()


def download(link: str) -> bytes:
    until = time.monotonic() + MAX_SECONDS
    for _ in range(MAX_REDIRECTS + 1):
        link = clean_link(link)
        with requests.get(link, stream=True, timeout=10, allow_redirects=False) as answer:
            if answer.is_redirect:
                link = urljoin(link, answer.headers["location"])
                continue
            if answer.status_code != 200:
                raise BadFeed(f"iCloud answered {answer.status_code}")
            body = bytearray()
            for chunk in answer.iter_content(64 * 1024):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise BadFeed("the calendar is too large")
                if time.monotonic() > until:
                    raise BadFeed("the download took too long")
        if not body.lstrip().startswith(b"BEGIN:VCALENDAR") or not body.rstrip().endswith(b"END:VCALENDAR"):
            raise BadFeed("not a complete calendar")  # keeps a cut-off file from deleting events
        return bytes(body)
    raise BadFeed("too many redirects")


def read(body: bytes, first: date, last: date) -> List[Event]:
    """The events between these days, repeating ones written out."""
    calendar = icalendar.Calendar.from_ical(body)
    calendar.subcomponents = [c for c in calendar.subcomponents if c.name != "VEVENT" or _is_usable(c)]
    found = recurring_ical_events.of(calendar, skip_bad_series=True).between(first, last + timedelta(days=1))
    events = [e for e in map(_event, islice(found, MAX_EVENTS)) if e]
    return sorted(set(events), key=lambda e: (e.starts_at, e.ends_at, e.title))


def _is_usable(event) -> bool:
    """One event without a start would otherwise stop the whole calendar from being read."""
    rules = event.get("RRULE") or []
    return "DTSTART" in event and not any(str(f).upper() in TOO_OFTEN for rule in (rules if isinstance(rules, list) else [rules]) for f in rule.get("FREQ", []))


def _event(e) -> Optional[Event]:
    if str(e.get("STATUS", "")).upper() == "CANCELLED":
        return None
    start = e["DTSTART"].dt
    end = e["DTEND"].dt if "DTEND" in e else start
    all_day = not isinstance(start, datetime)
    if all_day and end <= start:
        end = start + timedelta(days=1)
    return Event(_line(e.get("SUMMARY"), MAX_TITLE) or "Untitled", _line(e.get("LOCATION"), MAX_LOCATION), _local(start), _local(end), all_day,
                 # A birthday or a holiday takes no time. For a trip, the user says "away"
                 busy=not all_day and str(e.get("TRANSP", "")).upper() != "TRANSPARENT")


def _local(value) -> datetime:
    if not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day)
    return value.astimezone(TIMEZONE).replace(tzinfo=None) if value.tzinfo else value


def _line(value, limit: int) -> Optional[str]:
    text = " ".join(str(value or "").replace("\x00", "").split())
    return (text if len(text) <= limit else text[:limit - 1] + "…") or None


# --- the round ---------------------------------------------------------------------

def sync() -> None:
    """One round. A calendar that can't be read keeps the events it had."""
    global status
    links = {hashlib.sha256(link.encode()).hexdigest()[:16]: link for link in CALENDAR_ICS_URLS}
    calendar_service.keep_only(list(links))
    if not links:
        status = "off"
        return
    if len(ALLOWED_CHAT_IDS) != 1:  # it wouldn't be clear whose calendar it is
        status = "needs exactly one ALLOWED_CHAT_IDS"
        return
    chat_id = next(iter(ALLOWED_CHAT_IDS))
    user_id = user_service.get_or_create_user(chat_id, None)
    today, problems = now_local().date(), []
    for feed, link in links.items():
        try:
            new = calendar_service.replace(user_id, feed, read(download(link), today - timedelta(days=1), today + timedelta(days=DAYS_AHEAD)))
            _unsaid.update(plan_service.sessions_hit(user_id, new))
        except Exception as e:
            problems.append(str(e) if isinstance(e, BadFeed) else type(e).__name__)
            if isinstance(e, BadFeed):
                logger.error(f"Calendar not updated: {e}")
            else:
                log_failure(logger, "Calendar not updated", e)  # the type only: the message can hold the link
            calendar_service.failed(user_id, feed)
    status = f"failing: {problems[0]}" if problems else f"ok {now_local():%Y-%m-%d %H:%M}"
    _tell(user_id, chat_id)


def _tell(user_id: int, chat_id: int) -> None:
    """Offers a new time for sessions a new appointment landed on. Tried again next round if Telegram is down."""
    if not _unsaid:
        return
    for card in plan_service.after_change(user_id, _unsaid).get("_ui", []):
        text = "Something new in your calendar.\n\n" + card["card"]
        if not send_message(chat_id, text, reply_markup=card["keyboard"]):
            return
        chat_history_service.add_chat_message(user_id, "assistant", text)
    _unsaid.clear()


def _run(stop: threading.Event) -> None:
    while True:
        try:
            sync()
        except Exception as e:
            log_failure(logger, "Calendar round failed", e)
        if stop.wait(INTERVAL_SECONDS):
            return


def start(stop: threading.Event) -> None:
    """In its own thread, so a slow download can't hold up a reminder."""
    threading.Thread(target=_run, args=(stop,), daemon=True, name="calendar").start()
