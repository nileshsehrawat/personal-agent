"""The questions that open the day and the week. The user says what the plan is; the app only adds what they
already put on those days. Written in code: no AI call, and nothing old can slip in."""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from app.formatting import literal
from app.services import todo_service
from app.services.todo_service import week_end

MAX_LINES = 8
RECENT = 4  # messages: an answer often comes in two or three parts
_DAY = (
    "What do you need to get done today?",
    "What's the plan for today?",
    "What's on your list today?",
    "What would make today a good one?",
)
_WEEK = (
    "How's next week looking? Tell me what you want to get done and roughly how much time you have, and I'll spread it out.",
    "What do you want out of next week? Give me the list and how much time you've got, and I'll find the days.",
    "Next week: what needs to happen, and which days are already busy? I'll plan around it.",
)


def asked(messages: List[Dict[str, Any]]) -> Optional[str]:
    """'day' or 'week' if one of these questions was among the last messages, so the next one may answer it."""
    for m in reversed(messages[-RECENT:]):
        if m["role"] == "assistant":
            for ask, questions in (("day", _DAY), ("week", _WEEK)):
                if any(q in m["content"] for q in questions):
                    return ask
    return None


def message(user_id: int, ask: str, now: datetime) -> str:
    """ask: day or week, the coming one."""
    today = now.date()
    if ask == "week":
        first, last = week_end(today) + timedelta(days=1), week_end(today) + timedelta(days=7)
        text = _WEEK[first.toordinal() // 7 % len(_WEEK)]
    else:
        first = last = today
        hello = "Morning. " if now.hour < 12 else ""
        text = hello + _DAY[today.toordinal() % len(_DAY)]
    planned = [t for t in todo_service.find_todos(user_id, limit=todo_service.EVERYTHING)
               if t["due_date"] and first <= t["due_date"] <= last]
    if not planned:
        return text
    lines = []
    for t in planned[:MAX_LINES]:
        when = ([f"{t['due_date']:%a}"] if ask == "week" else []) + ([f"{t['due_time']:%H:%M}"] if t["due_time"] else [])
        lines.append("- " + " ".join([*when, literal(t["title"])]))
    if len(planned) > MAX_LINES:
        lines.append(f"- and {len(planned) - MAX_LINES} more")
    return f"{text}\n\nAlready planned:\n" + "\n".join(lines)
