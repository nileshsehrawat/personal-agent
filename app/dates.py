"""Turns the words people and models use for days and times into dates. Raises ValueError on anything unclear."""
import re
from datetime import date, datetime, time, timedelta
from typing import Optional, Set

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_FULL = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_ALIASES = {"tues": 1, "weds": 2, "thur": 3, "thurs": 3}
_GROUPS = {"daily": "daily", "everyday": "daily", "every day": "daily", "all": "daily",
           "weekdays": "mon,tue,wed,thu,fri", "weekends": "sat,sun"}


def parse_date(value) -> Optional[date]:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()


def parse_time(value) -> Optional[time]:
    """'18:30', '18:30:00', '6:30 pm', '6pm'."""
    if value in (None, ""):
        return None
    if isinstance(value, time):
        return value
    m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?(?::\d{2})?\s*(?:([ap])\.?m\.?)?", str(value).strip().lower())
    if not m or not (m[2] or m[3]):
        raise ValueError(f"Unclear time: {value!r}. Use HH:MM.")
    hour = int(m[1])
    if m[3]:
        if not 1 <= hour <= 12:
            raise ValueError(f"Unclear time: {value!r}. Use HH:MM.")
        hour = hour % 12 + (12 if m[3] == "p" else 0)
    return time(hour, int(m[2] or 0))


def day_index(word: str) -> int:
    word = word.strip().lower()
    if word in DAY_NAMES:
        return DAY_NAMES.index(word)
    if word in _FULL:
        return _FULL.index(word)
    if word in _ALIASES:
        return _ALIASES[word]
    raise ValueError(f"Unknown day: {word!r}. Use daily, weekdays, weekends or e.g. mon,wed,fri.")


def parse_days(days: Optional[str]) -> str:
    """'daily' or a sorted list like 'mon,wed,fri'. Understands groups and ranges such as 'mon-fri'."""
    text = re.sub(r"\s+", " ", (days or "daily").strip().lower())
    if text in _GROUPS:
        return _GROUPS[text]
    found = set()
    for part in filter(None, (p.strip() for p in re.split(r",|&|\band\b", text))):
        if part in _GROUPS and part != "daily":
            found |= {DAY_NAMES.index(d) for d in parse_days(part).split(",")}
            continue
        ends = re.split(r"\s*(?:-|\bto\b)\s*", part)
        if len(ends) == 2:
            first, last = day_index(ends[0]), day_index(ends[1])
            found |= {(first + n) % 7 for n in range((last - first) % 7 + 1)}
        else:
            found.add(day_index(part))
    if not found:
        raise ValueError(f"Unknown days: {days!r}.")
    return "daily" if len(found) == 7 else ",".join(DAY_NAMES[i] for i in sorted(found))


def days_label(days: str) -> str:
    return {"mon,tue,wed,thu,fri": "weekdays", "sat,sun": "weekends"}.get(days, days)


def runs_on(days: str, day: date) -> bool:
    return days == "daily" or DAY_NAMES[day.weekday()] in days.split(",")


_NAMED = {"yesterday": -1, "today": 0, "tonight": 0, "aaj": 0, "tomorrow": 1, "tmrw": 1, "kal": 1, "day after tomorrow": 2, "parso": 2}
_DAY_MONTH = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*|([a-z]{3})[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?")


def resolve_day(word: str, today: date, after: Optional[date] = None) -> date:
    """
    'today', 'tomorrow', a weekday (the next one, today included), 'next monday' (in next week),
    '2 jan' or YYYY-MM-DD. after: a weekday is counted from this date instead of today.
    """
    text = re.sub(r"\s+", " ", str(word).strip().lower())
    text = re.sub(r"^(?:" + "|".join(_FULL + DAY_NAMES) + r"),? (?=\d|[a-z]{3,9} \d)", "", text)  # "mon 4 jan"
    if text in ("weekend", "this weekend"):
        text = "sat"
    if text in _NAMED:
        return today + timedelta(days=_NAMED[text])
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return parse_date(text)
    m = _DAY_MONTH.fullmatch(text)
    if m:
        found = datetime.strptime(f"{m[1] or m[4]} {m[2] or m[3]} {today.year}", "%d %b %Y").date()
        return found if found >= today else found.replace(year=today.year + 1)
    try:
        if text.startswith("next "):
            return monday_of(today) + timedelta(days=7 + day_index(text[5:]))
        start = after or today
        return start + timedelta(days=(day_index(re.sub(r"^(?:this|on|coming) ", "", text)) - start.weekday()) % 7)
    except ValueError:
        raise ValueError(f"Unclear day: {word!r}. Use today, tomorrow, a weekday or YYYY-MM-DD.") from None


def past_days(text: Optional[str], today: date) -> Set[date]:
    """Days in the past week that something was done on: 'today', 'yesterday', 'mon,tue' or YYYY-MM-DD."""
    found = set()
    for word in filter(None, (w.strip().lower() for w in re.split(r",|&|\band\b", text or ""))):
        if word in ("today", "yesterday", "aaj"):
            found.add(resolve_day(word, today))
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", word):
            found.add(parse_date(word))
        else:
            for name in parse_days(word).split(","):
                found.add(today - timedelta(days=(today.weekday() - day_index(name)) % 7))
    return {d for d in found if today - timedelta(days=7) < d <= today}


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def next_at(at: time, now: datetime) -> date:
    """The day this clock time next comes up."""
    return now.date() if datetime.combine(now.date(), at) > now else now.date() + timedelta(days=1)
