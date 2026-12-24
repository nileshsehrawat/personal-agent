"""Todos: capture, search, update, complete and undo.

Priority is stored as 1-4 so it sorts; the labels below are what users and the model see.
Area and project are free text. New values are matched case-insensitively against the
user's existing ones, so "work" reuses "Work" instead of creating a second area.
"""
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional

from psycopg2.extras import Json, RealDictCursor

from app.config import now_local
from app.db_service import get_connection

PRIORITY_LABELS = {1: "urgent", 2: "high", 3: "medium", 4: "low"}
PRIORITY_VALUES = {v: k for k, v in PRIORITY_LABELS.items()}
OPEN_STATUSES = ("todo", "doing")
EDITABLE_FIELDS = {"title", "notes", "area", "project", "priority", "status", "due_date", "due_time",
                   "kind", "tags", "remind_before", "nudge"}
EVENT_LEAD = 30  # minutes. Tasks remind at their due time unless asked otherwise.
UNDO_WINDOW = timedelta(minutes=10)


# --- helpers -----------------------------------------------------------------

def parse_priority(value) -> Optional[int]:
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value if value in PRIORITY_LABELS else None
    value = str(value).strip().lower()
    if value in PRIORITY_VALUES:
        return PRIORITY_VALUES[value]
    if value in ("p1", "p2", "p3", "p4"):
        return int(value[1])
    return None


def _parse_date(value) -> Optional[date]:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()


def _parse_time(value) -> Optional[time]:
    if value in (None, ""):
        return None
    if isinstance(value, time):
        return value
    return datetime.strptime(str(value)[:5], "%H:%M").time()


def _clean_tags(tags) -> List[str]:
    """Lowercase, no '#', no duplicates."""
    return list(dict.fromkeys(t.strip().lstrip("#").lower() for t in tags or [] if t and t.strip(" #")))


def _lead(d: Optional[date], t: Optional[time], minutes: int, now: datetime) -> int:
    """Minutes before the due time to remind. If that moment has already passed, remind at the due time."""
    lead = max(0, int(minutes))
    if d and t and datetime.combine(d, t) - timedelta(minutes=lead) <= now:
        return 0
    return lead


def is_past(due_date, due_time) -> bool:
    """True for a full date and time more than 5 minutes ago, when a reminder would make no sense."""
    d, t = _parse_date(due_date), _parse_time(due_time)
    return bool(d and t) and datetime.combine(d, t) < now_local() - timedelta(minutes=5)


_FILLER = {"a", "an", "the", "my", "to", "for", "at", "and", "go", "going", "hit", "do", "doing", "get", "start",
           "finish", "complete", "all", "of", "some"}


def _key_words(title: str) -> frozenset:
    """The words that identify a todo: 'Hit the gym' and 'Go to the gym' are both {'gym'}."""
    return frozenset(re.findall(r"[^\W_]+", title.lower())) - _FILLER


def week_end(today: date) -> date:
    """Sunday of the current week."""
    return today + timedelta(days=6 - today.weekday())


def due_label(todo: Dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    """Human due text relative to now: 'overdue 2d', 'today 17:00', 'tomorrow', 'Fri 26 Dec'."""
    d = todo.get("due_date")
    if not d or todo.get("status") in ("done", "cancelled"):
        return None
    now = now or now_local()
    today = now.date()
    t = todo.get("due_time")
    at = f" {t.strftime('%H:%M')}" if t else ""
    if d < today:
        return f"overdue {(today - d).days}d"
    if d == today:
        if t and datetime.combine(d, t) < now:
            return f"overdue (was {t.strftime('%H:%M')})"
        return f"today{at}"
    if d == today + timedelta(days=1):
        return f"tomorrow{at}"
    if d <= week_end(today):
        return f"{d.strftime('%a')}{at}"
    return f"{d.strftime('%a %d %b')}{at}"


def to_public(todo: Dict[str, Any]) -> Dict[str, Any]:
    """Row as the model and API see it."""
    return {
        "id": todo["id"],
        "title": todo["title"],
        "kind": todo["kind"],
        "area": todo["area"],
        "tags": todo["tags"] or None,
        "project": todo["project"],
        "priority": PRIORITY_LABELS[todo["priority"]],
        "status": todo["status"],
        "due": due_label(todo),
        "due_date": str(todo["due_date"]) if todo["due_date"] else None,
        "due_time": todo["due_time"].strftime("%H:%M") if todo["due_time"] else None,
        "notes": todo["notes"],
        "completed_at": todo["completed_at"].strftime("%Y-%m-%d %H:%M") if todo["completed_at"] else None,
    }


def _jsonable(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, (date, time, datetime)) else v) for k, v in row.items()}


def _from_json(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    row = dict(snapshot)
    for k in ("due_date",):
        if row.get(k):
            row[k] = date.fromisoformat(row[k])
    if row.get("due_time"):
        row["due_time"] = time.fromisoformat(row["due_time"])
    for k in ("reminded_at", "created_at", "updated_at", "completed_at"):
        if row.get(k):
            row[k] = datetime.fromisoformat(row[k])
    return row


def _log(cursor, user_id: int, todo_id: int, action: str, before: Optional[Dict[str, Any]]):
    cursor.execute(
        "INSERT INTO todo_events (user_id, todo_id, action, before, created_at) VALUES (%s, %s, %s, %s, %s)",
        (user_id, todo_id, action, Json(_jsonable(before)) if before else None, now_local()),
    )


def _match_existing(cursor, user_id: int, column: str, value: Optional[str]) -> Optional[str]:
    """Reuse the user's existing spelling of an area or project."""
    if not value:
        return None
    value = value.strip()
    cursor.execute(
        f"SELECT {column} FROM todos WHERE user_id = %s AND lower({column}) = lower(%s) LIMIT 1",
        (user_id, value),
    )
    row = cursor.fetchone()
    if row:
        return row[column]
    # New area: capitalise ("work" becomes "Work"). Project names stay as typed.
    return value[:1].upper() + value[1:] if column == "area" else value


def _get(cursor, user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    cursor.execute("SELECT * FROM todos WHERE id = %s AND user_id = %s", (todo_id, user_id))
    return cursor.fetchone()


# --- queries -----------------------------------------------------------------

def known_areas_and_projects(user_id: int) -> Dict[str, List[str]]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT area FROM todos WHERE user_id = %s ORDER BY area", (user_id,))
    areas = [r[0] for r in cursor.fetchall()]
    cursor.execute(
        "SELECT DISTINCT project FROM todos WHERE user_id = %s AND project IS NOT NULL ORDER BY project",
        (user_id,),
    )
    projects = [r[0] for r in cursor.fetchall()]
    cursor.execute("SELECT DISTINCT unnest(tags) FROM todos WHERE user_id = %s ORDER BY 1", (user_id,))
    tags = [r[0] for r in cursor.fetchall()]
    conn.close()
    return {"areas": areas, "projects": projects, "tags": tags}


def get_todo(user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    row = _get(cursor, user_id, todo_id)
    conn.close()
    return row


def get_todos(user_id: int, ids: List[int]) -> List[Dict[str, Any]]:
    """These todos in the order given. Missing ones are left out."""
    if not ids:
        return []
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    cursor.execute("SELECT * FROM todos WHERE user_id = %s AND id = ANY(%s)", (user_id, list(ids)))
    found = {r["id"]: r for r in cursor.fetchall()}
    conn.close()
    return [found[i] for i in dict.fromkeys(ids) if i in found]


def find_todos(
    user_id: int,
    status: str = "open",
    window: str = "all",
    area: Optional[str] = None,
    project: Optional[str] = None,
    priority: Optional[str] = None,
    text: Optional[str] = None,
    kind: Optional[str] = None,
    tag: Optional[str] = None,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """
    status: open | done | cancelled | all.
    window for open todos: today (overdue, due today or urgent), overdue, week (due by Sunday),
    later (due after Sunday), nodate, all.
    window for done todos (by completion time): today, week (since Monday), month, all.
    """
    now = now_local()
    today = now.date()
    where = ["user_id = %s"]
    params: List[Any] = [user_id]

    if status == "open":
        where.append("status IN ('todo', 'doing')")
        # An event that has happened is over, not overdue
        where.append("NOT (kind = 'event' AND due_date IS NOT NULL AND due_date + COALESCE(due_time, '23:59') < %s)")
        params.append(now)
    elif status in ("done", "cancelled"):
        where.append("status = %s")
        params.append(status)

    if status in ("done", "cancelled"):
        since = {
            "today": today,
            "week": today - timedelta(days=today.weekday()),
            "month": today.replace(day=1),
        }.get(window)
        if since:
            where.append("completed_at >= %s")
            params.append(datetime.combine(since, time.min))
    else:
        if window == "today":
            where.append("(due_date <= %s OR priority = 1)")
            params.append(today)
        elif window == "overdue":
            where.append("due_date < %s")
            params.append(today)
        elif window == "week":
            where.append("due_date <= %s")
            params.append(week_end(today))
        elif window == "later":
            where.append("due_date > %s")
            params.append(week_end(today))
        elif window == "nodate":
            where.append("due_date IS NULL")

    if area:
        where.append("lower(area) = lower(%s)")
        params.append(area.strip())
    if project:
        where.append("lower(project) = lower(%s)")
        params.append(project.strip())
    if kind:
        where.append("kind = %s")
        params.append(kind)
    if tag:
        where.append("%s = ANY(tags)")
        params.append(tag.strip().lstrip("#").lower())
    p = parse_priority(priority)
    if p:
        where.append("priority = %s")
        params.append(p)
    if text:
        where.append("(title ILIKE %s OR notes ILIKE %s)")
        params += [f"%{text}%", f"%{text}%"]

    order = (
        "completed_at DESC"
        if status in ("done", "cancelled")
        else "due_date ASC NULLS LAST, due_time ASC NULLS LAST, priority ASC, created_at ASC"
    )
    params.append(limit)
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    cursor.execute(f"SELECT * FROM todos WHERE {' AND '.join(where)} ORDER BY {order} LIMIT %s", params)
    rows = cursor.fetchall()
    conn.close()
    return rows


def actionable_todos(user_id: int, limit: int = 8) -> List[Dict[str, Any]]:
    """Overdue, due today, or urgent: the todos that get buttons in briefs."""
    return find_todos(user_id, status="open", window="today", kind="task", limit=limit)


# --- changes -----------------------------------------------------------------

def add_todo(
    user_id: int,
    title: str,
    area: Optional[str] = None,
    project: Optional[str] = None,
    priority: Optional[str] = None,
    due_date: Optional[str] = None,
    due_time: Optional[str] = None,
    notes: Optional[str] = None,
    kind: Optional[str] = None,
    tags: Optional[List[str]] = None,
    remind_before: Optional[int] = None,
    nudge: Optional[str] = None,
) -> Dict[str, Any]:
    now = now_local()
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    area = _match_existing(cursor, user_id, "area", area) or "Personal"
    project = _match_existing(cursor, user_id, "project", project)
    d, t = _parse_date(due_date), _parse_time(due_time)
    if remind_before is None:
        remind_before = EVENT_LEAD if kind == "event" else 0
    if t and not d:
        d = now.date() if datetime.combine(now.date(), t) > now else now.date() + timedelta(days=1)
    # A model can repeat a call it already made; the same open item is returned instead of added twice
    cursor.execute(
        """SELECT * FROM todos WHERE user_id = %s AND lower(title) = lower(%s) AND status IN ('todo', 'doing')
           AND due_date IS NOT DISTINCT FROM %s AND due_time IS NOT DISTINCT FROM %s LIMIT 1""",
        (user_id, title.strip(), d, t),
    )
    existing = cursor.fetchone()
    if existing:
        conn.close()
        return existing
    # "Hit the gym" today, then "remind me about going to the gym at 6:30": one todo, now with a time
    if t:
        cursor.execute(
            """SELECT * FROM todos WHERE user_id = %s AND status IN ('todo', 'doing') AND due_time IS NULL
               AND (due_date IS NULL OR due_date = %s) ORDER BY id""",
            (user_id, d),
        )
        words = _key_words(title)
        same = next((r for r in cursor.fetchall() if words and _key_words(r["title"]) == words), None)
        if same:
            conn.close()
            return update_todo(user_id, same["id"], due_date=d, due_time=t, remind_before=remind_before,
                               nudge=nudge, kind=kind, append_note=notes, priority=priority)
    cursor.execute(
        """INSERT INTO todos (user_id, title, notes, area, project, priority, due_date, due_time, kind, tags,
                              remind_before, nudge, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (user_id, title.strip(), notes, area, project, parse_priority(priority) or 3, d, t, kind or "task",
         _clean_tags(tags), _lead(d, t, remind_before, now), nudge or None, now, now),
    )
    row = cursor.fetchone()
    _log(cursor, user_id, row["id"], "create", None)
    conn.commit()
    conn.close()
    return row


def update_todo(user_id: int, todo_id: int, **changes) -> Optional[Dict[str, Any]]:
    """Applies the given fields. Pass "" to clear an optional field. Returns the new row or None."""
    extra_note = changes.pop("append_note", None)
    changes = {k: v for k, v in changes.items() if k in EDITABLE_FIELDS and v is not None}
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    before = _get(cursor, user_id, todo_id)
    if not before:
        conn.close()
        return None
    now = now_local()
    values: Dict[str, Any] = {}
    for k, v in changes.items():
        if k == "priority":
            p = parse_priority(v)
            if p:
                values[k] = p
        elif k == "due_date":
            values[k] = _parse_date(v)
        elif k == "due_time":
            values[k] = _parse_time(v)
        elif k == "area":
            values[k] = _match_existing(cursor, user_id, "area", v) or "Personal"
        elif k == "project":
            values[k] = _match_existing(cursor, user_id, "project", v)
        elif k == "status":
            if v not in ("todo", "doing", "done", "cancelled"):
                continue
            values[k] = v
            values["completed_at"] = now if v in ("done", "cancelled") else None
        elif k == "tags":
            values[k] = _clean_tags(v)
        elif k in ("notes", "nudge"):
            values[k] = v or None
        elif k == "remind_before":
            continue  # handled below, it depends on the final due time
        else:
            values[k] = v
    if "title" in values and "nudge" not in values:
        values["nudge"] = None  # it was written for the old title
    if extra_note:
        current = values.get("notes", before["notes"])
        values["notes"] = f"{current}\n{extra_note}" if current else extra_note
    if "due_time" in values and values["due_time"] and not (values.get("due_date") or before["due_date"]):
        values["due_date"] = now.date()
    if "due_date" in values or "due_time" in values or "remind_before" in changes:
        values["reminded_at"] = None  # rescheduled: remind again
        values["remind_before"] = _lead(
            values.get("due_date", before["due_date"]), values.get("due_time", before["due_time"]),
            changes.get("remind_before", before["remind_before"]), now)
    if not values:
        conn.close()
        return before
    values["updated_at"] = now
    sets = ", ".join(f"{k} = %s" for k in values)
    cursor.execute(
        f"UPDATE todos SET {sets} WHERE id = %s AND user_id = %s RETURNING *",
        (*values.values(), todo_id, user_id),
    )
    row = cursor.fetchone()
    action = values.get("status") if values.get("status") in ("done", "cancelled") else "update"
    _log(cursor, user_id, todo_id, action, before)
    conn.commit()
    conn.close()
    return row


def repeat_todo(user_id: int, title: str, at: time, nudge: Optional[str] = None) -> Dict[str, Any]:
    """Today's copy of a repeating chore. One still open from before moves to today instead of piling up."""
    today = now_local().date()
    for t in find_todos(user_id, text=title, kind="task"):
        if t["title"].lower() == title.strip().lower():
            return update_todo(user_id, t["id"], due_date=today, due_time=at, remind_before=0, nudge=nudge)
    return add_todo(user_id, title, due_date=today, due_time=at, remind_before=0, nudge=nudge)


def complete_todo(user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    return update_todo(user_id, todo_id, status="done")


def toggle_done(user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    todo = get_todo(user_id, todo_id)
    return todo and update_todo(user_id, todo_id, status="todo" if todo["status"] == "done" else "done")


def snooze_todo(user_id: int, todo_id: int, hours: int = 0, days: int = 0) -> Optional[Dict[str, Any]]:
    """Moves the due time forward. With no due time, +hours counts from now."""
    todo = get_todo(user_id, todo_id)
    if not todo:
        return None
    now = now_local()
    if days:
        base = max(todo["due_date"] or now.date(), now.date())
        return update_todo(user_id, todo_id, due_date=base + timedelta(days=days))
    base = datetime.combine(todo["due_date"], todo["due_time"]) if todo["due_date"] and todo["due_time"] else now
    new = max(base, now) + timedelta(hours=hours)
    return update_todo(user_id, todo_id, due_date=new.date(), due_time=new.time().replace(second=0, microsecond=0),
                       remind_before=0)


def delete_todo(user_id: int, todo_id: int) -> bool:
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    before = _get(cursor, user_id, todo_id)
    if not before:
        conn.close()
        return False
    cursor.execute("DELETE FROM todos WHERE id = %s AND user_id = %s", (todo_id, user_id))
    _log(cursor, user_id, todo_id, "delete", before)
    conn.commit()
    conn.close()
    return True


def undo_last(user_id: int) -> Optional[str]:
    """Reverts the user's most recent todo change from the last 10 minutes. Returns a description."""
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    cursor.execute(
        """SELECT * FROM todo_events WHERE user_id = %s AND undone = FALSE AND created_at >= %s
           ORDER BY id DESC LIMIT 1""",
        (user_id, now_local() - UNDO_WINDOW),
    )
    event = cursor.fetchone()
    if not event:
        conn.close()
        return None
    todo_id, action = event["todo_id"], event["action"]
    if action == "create":
        cursor.execute("SELECT title FROM todos WHERE id = %s AND user_id = %s", (todo_id, user_id))
        row = cursor.fetchone()
        cursor.execute("DELETE FROM todos WHERE id = %s AND user_id = %s", (todo_id, user_id))
        result = f"Removed the todo I just added: {row['title'] if row else todo_id}"
    else:
        before = _from_json(event["before"])
        cols = [c for c in before if c != "id"]
        if action == "delete":
            cursor.execute(
                f"INSERT INTO todos (id, {', '.join(cols)}) VALUES (%s, {', '.join(['%s'] * len(cols))})",
                (todo_id, *[before[c] for c in cols]),
            )
            result = f"Restored deleted todo: {before['title']}"
        else:
            cursor.execute(
                f"UPDATE todos SET {', '.join(f'{c} = %s' for c in cols)} WHERE id = %s AND user_id = %s",
                (*[before[c] for c in cols], todo_id, user_id),
            )
            verb = {"done": "Marked as not done", "cancelled": "Reopened"}.get(action, "Reverted the change to")
            result = f"{verb}: {before['title']}"
    cursor.execute("UPDATE todo_events SET undone = TRUE WHERE id = %s", (event["id"],))
    conn.commit()
    conn.close()
    return result


_REMINDABLE = """t.status IN ('todo', 'doing') AND t.due_date IS NOT NULL AND t.due_time IS NOT NULL
             AND t.reminded_at IS NULL"""
_REMIND_AT = "(t.due_date + t.due_time - t.remind_before * interval '1 minute')"


def due_for_reminder() -> List[Dict[str, Any]]:
    """Open timed todos whose reminder time has come, with the user's chat ID. Skips ones over 6 hours old."""
    now = now_local()
    conn = get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)
    cursor.execute(
        f"""SELECT t.*, u.telegram_id FROM todos t JOIN users u ON u.id = t.user_id
           WHERE {_REMINDABLE} AND {_REMIND_AT} <= %s AND t.due_date + t.due_time >= %s""",
        (now, now - timedelta(hours=6)),
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


def next_reminder_at() -> Optional[datetime]:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(f"SELECT min({_REMIND_AT}) FROM todos t WHERE {_REMINDABLE} AND {_REMIND_AT} > %s", (now_local(),))
    value = cursor.fetchone()[0]
    conn.close()
    return value


def claim_reminder(todo_id: int) -> bool:
    """Marks the todo reminded. False if another tick got there first."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE todos SET reminded_at = %s WHERE id = %s AND reminded_at IS NULL RETURNING id",
        (now_local(), todo_id),
    )
    ok = cursor.fetchone() is not None
    conn.commit()
    conn.close()
    return ok


def release_reminder(todo_id: int) -> None:
    """Undoes claim_reminder after a failed send, so the next tick tries again."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE todos SET reminded_at = NULL WHERE id = %s", (todo_id,))
    conn.commit()
    conn.close()
