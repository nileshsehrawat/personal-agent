"""How a todo looks in Telegram. Drawn from the database row, so the model never types these details."""
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.config import now_local
from app.formatting import literal, words
from app.services.todo_service import PRIORITY_LABELS, due_label

# Telegram has no coloured text, so priority is a coloured dot
PRIORITY_DOTS = {1: "🔴", 2: "🟠", 3: "🔵", 4: "⚪"}
DONE_DOT = "🟢"
PAGE = 50  # todos in one message, each with a button. Telegram allows 100 buttons
# A list line such as '- #12 Fix login' or '#12 Fix login'
LISTED_TODO = re.compile(r"^[ \t]*(?:(?:[-•*]|\d+[.)])[ \t]*)?[*_`]*#(\d{1,9})\b(.*)$", re.M)


def dot(todo: Dict[str, Any]) -> str:
    return DONE_DOT if todo["status"] == "done" else PRIORITY_DOTS[todo["priority"]]


def _when(moment: datetime, now: datetime) -> str:
    days = (now.date() - moment.date()).days
    if days in (0, 1):
        return f"{('today', 'yesterday')[days]} {moment:%H:%M}"
    return f"{moment:%d %b %H:%M}" if moment.year == now.year else f"{moment:%d %b %Y}"


def _age(moment: datetime, now: datetime) -> str:
    minutes = int((now - moment).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes}m ago"
    return f"{minutes // 60}h ago" if minutes < 1440 else f"{minutes // 1440}d ago"


def todo_card(todo: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """Three lines: title; priority, due, place and tags; when it was added."""
    now = now or now_local()
    title = literal(todo["title"])
    if "`" not in title:  # bold can't wrap code
        title = f"*{title}*"
    details = [PRIORITY_LABELS[todo["priority"]].capitalize()]
    if todo["kind"] == "event":
        details.append("👥 event")
    due = due_label(todo, now)
    if due:
        details.append(f"{'⚠️' if due.startswith('overdue') else '⏰'} {due}")
    details.append("📁 " + todo["area"] + (f" / {todo['project']}" if todo["project"] else ""))
    details += [f"#{t}" for t in todo["tags"]]
    history = f"🕓 Added {_when(todo['created_at'], now)} ({_age(todo['created_at'], now)})"
    if todo["status"] == "done" and todo["completed_at"]:
        history = f"🏁 Finished {_when(todo['completed_at'], now)} · added {_when(todo['created_at'], now)}"
    return f"{dot(todo)} {title} `#{todo['id']}`\n{literal(' · '.join(details))}\n{history}"


def card_list(todos: List[Dict[str, Any]]) -> str:
    return "\n\n".join(todo_card(t) for t in todos)


def page(todos: List[Dict[str, Any]], command: str, number: int = 1) -> Tuple[List[Dict[str, Any]], str]:
    """The todos that fit in one message, and a line about the others. command shows this same list, page by page."""
    pages = max(1, -(-len(todos) // PAGE))
    number = min(max(1, number), pages)
    if pages == 1:
        return todos, ""
    shown = todos[(number - 1) * PAGE:number * PAGE]
    other = number + 1 if number < pages else 1
    return shown, f"\n\n{len(todos) - len(shown)} more not shown here. See them with {command} {other}"


def grouped_cards(todos: List[Dict[str, Any]], heading: str) -> str:
    """All todos under their areas, with a count per priority on top."""
    counts = [(PRIORITY_DOTS[p], sum(t["priority"] == p for t in todos)) for p in PRIORITY_DOTS]
    parts = [f"*{heading}* ({len(todos)})  " + "  ".join(f"{d} {n}" for d, n in counts if n)]
    for area in dict.fromkeys(t["area"] for t in todos):
        parts.append(f"*{area.upper()}*\n\n" + card_list([t for t in todos if t["area"] == area]))
    return "\n\n".join(parts)


def listed_ids(text: str) -> List[int]:
    return [int(m.group(1)) for m in LISTED_TODO.finditer(text)]


def without_lists(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", LISTED_TODO.sub("", text)).strip()


def _letters(text: str) -> str:
    return "".join(words(text))


def expand_cards(text: str, todos: List[Dict[str, Any]]) -> str:
    """Turns lines like '- #12 Fix login' into full cards. A sentence that only mentions #12 stays as it is."""
    by_id = {t["id"]: t for t in todos}

    def card(match):
        todo = by_id.get(int(match.group(1)))
        if not todo or not _letters(match.group(2)).startswith(_letters(todo["title"])[:15]):
            return match.group(0)
        return f"\n{todo_card(todo)}\n"

    return re.sub(r"\n{3,}", "\n\n", LISTED_TODO.sub(card, text)).strip()
