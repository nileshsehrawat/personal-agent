"""The done log as weekly notes, for the Obsidian plugin in obsidian/done-log. Read only."""
import hashlib
import hmac
import re
from datetime import date, datetime, time, timedelta
from itertools import groupby
from typing import Any, Dict, List

from app.config import TELEGRAM_WEBHOOK_SECRET, now_local
from app.db_service import tx

MAX_WEEKS = 520


def key() -> str:
    """What the plugin has to send. It follows from the webhook secret, so there is nothing more to set up, and it opens only this log."""
    return hmac.new(TELEGRAM_WEBHOOK_SECRET.encode(), b"done-log", hashlib.sha256).hexdigest() if TELEGRAM_WEBHOOK_SECRET else ""


def notes(user_id: int, weeks: int) -> List[Dict[str, Any]]:
    """One note per week, oldest first. The latest weeks are there even when empty, so a note can lose a todo that was reopened."""
    today = now_local().date()
    this_monday = today - timedelta(days=today.weekday())
    first = this_monday - timedelta(weeks=min(max(weeks, 1), MAX_WEEKS) - 1)
    with tx() as cur:
        cur.execute("""SELECT title, area, project, tags, completed_at FROM todos
                       WHERE user_id = %s AND status = 'done' AND kind = 'task' AND completed_at >= %s ORDER BY completed_at, id""",
                    (user_id, datetime.combine(first, time.min)))
        found = {monday: list(rows) for monday, rows in groupby(cur.fetchall(), key=lambda t: _monday(t["completed_at"].date()))}
    return [{"week": f"{monday:%G-W%V}", "count": len(found.get(monday, [])), "text": _note(monday, found.get(monday, []))}
            for monday in (first + timedelta(weeks=n) for n in range((this_monday - first).days // 7 + 1))]


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _note(monday: date, todos: List[Dict[str, Any]]) -> str:
    areas: Dict[str, int] = {}
    for t in todos:
        areas[t["area"]] = areas.get(t["area"], 0) + 1
    lines = [f"# Done, {monday:%d %b} to {monday + timedelta(days=6):%d %b %Y}", "",
             f"**{len(todos)} done**" + "".join(f" · {_plain(a)} {n}" for a, n in sorted(areas.items(), key=lambda x: (-x[1], x[0])))]
    for day, rows in groupby(todos, key=lambda t: t["completed_at"].date()):
        lines += ["", f"## {day:%A %d %b}", ""]
        for t in rows:
            where = " / ".join(_plain(x) for x in (t["area"], t["project"]) if x)
            lines.append(f"- [x] {t['completed_at']:%H:%M} {_plain(t['title'])} · {where}" + "".join(f" · {_plain(tag)}" for tag in t["tags"] or []))
    return "\n".join(lines) + "\n"


def _plain(text: str) -> str:
    """A title can come from a stranger's mail, so in the note it must not turn into a picture, link, HTML or code."""
    return re.sub(r"([\\`*_\[\]<>#$%~|=]|:(?=\S))", r"\\\1", " ".join(text.split()))
