"""Checks on what the user literally asked for, applied to the model's tool arguments."""
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from app.config import now_local

_REMIND = re.compile(r"\b(?:remind|nudge|ping|alert)\b(.*?)(?=[.!?](?:\s|$)|\n|\b(?:remind|nudge|ping|alert)\b|$)", re.I | re.S)
_LEAD = re.compile(r"\b(?:before|early|earlier|ahead|prior|advance)\b", re.I)
_CLOCK = re.compile(r"(\bat\s+)?\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])?(?:\.?m\b\.?)?", re.I)
_RELATIVE = re.compile(r"\bin\s+(?:\d+|an?|half an)\s*(?:m|min|mins|minutes?|h|hrs?|hours?)\b", re.I)


def _asks_for(text: str, hour: int, minute: int) -> Optional[str]:
    """'exact' if text names this clock time, 'either' if it could be am or pm ('6:30'), else None."""
    for at, h, m, half in _CLOCK.findall(text):
        if not (at or m or half) or int(m or 0) != minute:
            continue
        h = int(h)
        if half:
            h = h % 12 + (12 if half.lower() == "p" else 0)
        if not half and h <= 12 and h % 12 == hour % 12:
            return "either"
        if h == hour:
            return "exact"
    return None


def exact_reminder(message: str, tool: str, args: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    'Remind me at 6:30' means a ping at 6:30 with a Done button, even if the model filed it as
    an event, which would remind 30 minutes early. If '9:30' was read as a morning already gone,
    it means tonight. Other items in the message are left alone.
    """
    now = now or now_local()
    if tool not in ("add_todo", "update_todo") or not args.get("due_time"):
        return args
    try:
        hour, minute = (int(x) for x in str(args["due_time"]).split(":")[:2])
    except ValueError:
        return args
    for part in _REMIND.findall(message):
        named = _asks_for(part, hour, minute)
        if _LEAD.search(part) or not (named or _RELATIVE.search(part)):
            continue
        fixed = {**args, "kind": "task", "remind_before": 0}
        today = now.strftime("%Y-%m-%d")
        if named == "either" and hour < 12 and (args.get("due_date") or today) == today and "morning" not in part.lower():
            morning = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if morning <= now < morning + timedelta(hours=12):
                fixed.update(due_date=today, due_time=f"{hour + 12:02d}:{minute:02d}")
        return fixed
    return args
