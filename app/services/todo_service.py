"""Todos and events: capture, search, change, undo, and which reminder is due.

Priority is stored as 1-4 so it sorts; the labels below are what users and the model see.
Area and project are free text, matched case-insensitively against existing values, so "work"
reuses "Work"."""
import re
import unicodedata
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, Iterable, List, Optional

from psycopg2.extras import Json

from app.config import ALLOWED_CHAT_IDS, now_local
from app.dates import monday_of, next_at, parse_date, parse_time
from app.db_service import tx
from app.formatting import words

PRIORITY_LABELS = {1: "urgent", 2: "high", 3: "medium", 4: "low"}
PRIORITY_VALUES = {v: k for k, v in PRIORITY_LABELS.items()}
OPEN_STATUSES = ("todo", "doing")
EDITABLE_FIELDS = {"title", "notes", "area", "project", "priority", "status", "due_date", "due_time",
                   "kind", "tags", "remind_before", "nudge", "minutes"}
MAX_TITLE, MAX_NOTES = 300, 4000
EVENT_LEAD = 30  # minutes. Tasks remind at their due time unless asked otherwise.
EVENT_SNOOZE = timedelta(minutes=10)
EVERYTHING = 1000  # a limit no real list reaches
UNDO_WINDOW = timedelta(minutes=10)
LEASE = timedelta(minutes=2)
# How long after its time a reminder is still worth sending, for example after a night asleep
TASK_GRACE, EVENT_GRACE = timedelta(hours=12), timedelta(hours=1)

# Set while handling one message or tap. Everything changed in it is undone together.
_batch: ContextVar[Optional[str]] = ContextVar("batch", default=None)


@contextmanager
def user_action():
    """Groups the changes made for one message or tap, and marks them as the user's own."""
    token = _batch.set(uuid.uuid4().hex)
    try:
        yield _batch.get()
    finally:
        _batch.reset(token)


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


def _clean_tags(tags) -> List[str]:
    """Lowercase, no '#', no duplicates."""
    return list(dict.fromkeys(t.strip().lstrip("#").lower()[:30] for t in tags or [] if t and t.strip(" #")))[:10]


def _clean_title(title: str) -> str:
    """One line, so a title can't pose as another line of a list or prompt."""
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", title).strip())[:MAX_TITLE]


def _remind_at(d: Optional[date], t: Optional[time], lead: int, now: datetime) -> Optional[datetime]:
    """When to remind. If the lead time has already begun, at the due time. None if that has passed too."""
    if not d or not t:
        return None
    due = datetime.combine(d, t)
    if due < now - timedelta(minutes=5):
        return None
    early = due - timedelta(minutes=lead)
    return early if early > now else due


def is_past(due_date, due_time) -> bool:
    """True for a full date and time more than 5 minutes ago, when a reminder would make no sense."""
    d, t = parse_date(due_date), parse_time(due_time)
    return bool(d and t) and datetime.combine(d, t) < now_local() - timedelta(minutes=5)


_FILLER = {"a", "an", "the", "my", "to", "for", "at", "and", "go", "going", "hit", "do", "doing", "get", "some"}


FINISHED_WITHIN = timedelta(hours=36)


def key_words(title: str) -> frozenset:
    """The words that identify a todo: 'Hit the gym' and 'Go to the gym' are both {'gym'}."""
    return frozenset(words(title)) - _FILLER


def subject(title: str) -> frozenset:
    """Equal for 'Finish 2 TOC lectures' and 'Complete TOC lectures'."""
    return frozenset(w for w in key_words(title) if not w.isdigit()) - {"finish", "complete"}


def just_finished(user_id: int, title: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """What was completed in the last day and a half, latest first. title: only todos about the same thing."""
    done = [t for t in find_todos(user_id, status="done", limit=limit) if t["completed_at"] >= now_local() - FINISHED_WITHIN]
    return done if title is None else [t for t in done if subject(title) and subject(t["title"]) == subject(title)]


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
        "minutes": todo["minutes"],
        "reminder": f"{todo['remind_at']:%a %H:%M}" if todo["remind_at"] and not todo["reminded_at"] else None,
        "notes": todo["notes"],
        "completed_at": todo["completed_at"].strftime("%Y-%m-%d %H:%M") if todo["completed_at"] else None,
    }


def _jsonable(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, (date, time, datetime)) else v) for k, v in row.items()}


def _from_json(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    row = {**snapshot, "claimed_until": None}
    readers = {"due_date": date, "due_time": time, "reminded_at": datetime, "remind_at": datetime,
               "created_at": datetime, "updated_at": datetime, "completed_at": datetime}
    for key, reader in readers.items():
        if row.get(key):
            row[key] = reader.fromisoformat(row[key])
    return row


def _log(cur, user_id: int, todo_id: int, action: str, before: Optional[Dict[str, Any]], changed: Iterable[str] = ()):
    batch = _batch.get()
    cur.execute(
        """INSERT INTO todo_events (user_id, todo_id, action, before, changed, batch, actor, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (user_id, todo_id, action, Json(_jsonable(before)) if before else None, list(changed),
         batch or uuid.uuid4().hex, "user" if batch else "system", now_local()),
    )


def _match_existing(cur, user_id: int, column: str, value: Optional[str]) -> Optional[str]:
    """Reuse the user's existing spelling of an area or project."""
    value = _clean_title(value or "")[:60]
    if not value:
        return None
    cur.execute(
        f"SELECT {column} FROM todos WHERE user_id = %s AND lower({column}) = lower(%s) LIMIT 1", (user_id, value)
    )
    row = cur.fetchone()
    if row:
        return row[column]
    # New area: capitalise ("work" becomes "Work"). Project names stay as typed.
    return value[:1].upper() + value[1:] if column == "area" else value


def _get(cur, user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    cur.execute("SELECT * FROM todos WHERE id = %s AND user_id = %s FOR UPDATE", (todo_id, user_id))
    return cur.fetchone()


# --- queries -----------------------------------------------------------------

def known_areas_and_projects(user_id: int) -> Dict[str, List[str]]:
    with tx() as cur:
        cur.execute(
            """SELECT array(SELECT DISTINCT area FROM todos WHERE user_id = %(u)s ORDER BY 1 LIMIT 30) AS areas,
                      array(SELECT DISTINCT project FROM todos WHERE user_id = %(u)s AND project IS NOT NULL
                            ORDER BY 1 LIMIT 30) AS projects,
                      array(SELECT DISTINCT unnest(tags) FROM todos WHERE user_id = %(u)s ORDER BY 1 LIMIT 30) AS tags""",
            {"u": user_id},
        )
        return dict(cur.fetchone())


def get_todos(user_id: int, ids: List[int]) -> List[Dict[str, Any]]:
    """These todos in the order given. Missing ones are left out."""
    if not ids:
        return []
    with tx() as cur:
        cur.execute("SELECT * FROM todos WHERE user_id = %s AND id = ANY(%s)", (user_id, list(ids)))
        found = {r["id"]: r for r in cur.fetchall()}
    return [found[i] for i in dict.fromkeys(ids) if i in found]


def get_todo(user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    return next(iter(get_todos(user_id, [todo_id])), None)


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
    month (due by the end of it), later (due after Sunday), nodate, all.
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
            where.append("(due_date < %s OR (due_date = %s AND due_time < %s))")
            params += [today, today, now.time()]
        elif window == "week":
            where.append("due_date <= %s")
            params.append(week_end(today))
        elif window == "month":
            where.append("due_date < %s")
            params.append((today.replace(day=1) + timedelta(days=32)).replace(day=1))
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
        pattern = "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"
        params += [pattern, pattern]

    order = (
        "completed_at DESC"
        if status in ("done", "cancelled")
        else "due_date ASC NULLS LAST, due_time ASC NULLS LAST, priority ASC, created_at ASC"
    )
    params.append(limit)
    with tx() as cur:
        cur.execute(f"SELECT * FROM todos WHERE {' AND '.join(where)} ORDER BY {order} LIMIT %s", params)
        return cur.fetchall()


def actionable_todos(user_id: int, limit: int = EVERYTHING) -> List[Dict[str, Any]]:
    """Overdue, due today, or urgent."""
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
    minutes: Optional[int] = None,
) -> Dict[str, Any]:
    """The new row, or the open todo it repeats, marked with 'existing'."""
    now = now_local()
    title = _clean_title(title)
    if not title:
        raise ValueError("A todo needs a title.")
    d, t = parse_date(due_date), parse_time(due_time)
    if t and not d:
        d = next_at(t, now)
    kind = kind if kind in ("task", "event") else "task"
    lead = max(0, int(remind_before)) if remind_before is not None else EVENT_LEAD if kind == "event" else 0
    with tx() as cur:
        # A model can repeat a call it already made; the same open item is returned instead of added twice
        cur.execute(
            """SELECT * FROM todos WHERE user_id = %s AND lower(title) = lower(%s) AND status IN ('todo', 'doing')
               AND due_date IS NOT DISTINCT FROM %s AND due_time IS NOT DISTINCT FROM %s LIMIT 1""",
            (user_id, title, d, t),
        )
        existing = cur.fetchone()
        if existing:
            _log(cur, user_id, existing["id"], "noop", None)
            return {**existing, "existing": True}
        # "Hit the gym" today, then "remind me about going to the gym at 6:30": one todo, now with a time
        if t:
            cur.execute(
                """SELECT * FROM todos WHERE user_id = %s AND status IN ('todo', 'doing')
                   AND (due_time IS NULL OR habit_id IS NOT NULL) AND (due_date IS NULL OR due_date = %s) ORDER BY id""",
                (user_id, d),
            )
            named = key_words(title)
            same = next((r for r in cur.fetchall() if named and key_words(r["title"]) == named), None)
            if same:
                return _update(cur, user_id, same["id"], due_date=d, due_time=t, remind_before=lead, nudge=nudge,
                               kind=kind, append_note=notes, priority=priority, minutes=minutes, area=area,
                               project=project or None, tags=[*same["tags"], *tags] if tags else None)
        goal = _goal_named(cur, user_id, title, d) if d and kind == "task" else None
        if goal:
            minutes = minutes or goal["minutes"]
        return _insert(cur, user_id, title=title, habit_id=goal and goal["id"], notes=(notes or "")[:MAX_NOTES] or None,
                       area=_match_existing(cur, user_id, "area", area) or "Personal",
                       project=_match_existing(cur, user_id, "project", project), priority=parse_priority(priority) or 3,
                       due_date=d, due_time=t, kind=kind, tags=_clean_tags(tags), remind_before=lead,
                       remind_at=_remind_at(d, t, lead, now), nudge=(nudge or "")[:200] or None, minutes=minutes or None)


def _goal_named(cur, user_id: int, title: str, day: date) -> Optional[Dict[str, Any]]:
    """The weekly goal that a todo like 'Gym' on this day counts towards."""
    monday = monday_of(day)
    cur.execute("""SELECT h.* FROM habits h LEFT JOIN goal_weeks w ON w.habit_id = h.id AND w.monday = %s WHERE h.user_id = %s
                   AND COALESCE(w.target, CASE WHEN h.goal_from <= %s THEN h.per_week END) > 0""", (monday, user_id, monday + timedelta(days=6)))
    named = key_words(title)
    return next((h for h in cur.fetchall() if named and key_words(h["name"]) == named), None)


def _insert(cur, user_id: int, **values) -> Dict[str, Any]:
    now = now_local()
    values = {"user_id": user_id, **values, "created_at": now, "updated_at": now}
    cur.execute(
        f"INSERT INTO todos ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING *",
        list(values.values()),
    )
    row = cur.fetchone()
    _log(cur, user_id, row["id"], "create", None)
    return row


def update_todo(user_id: int, todo_id: int, **changes) -> Optional[Dict[str, Any]]:
    """Applies the given fields. Pass "" to clear an optional field. Returns the new row or None."""
    with tx() as cur:
        return _update(cur, user_id, todo_id, **changes)


def _update(cur, user_id: int, todo_id: int, append_note: Optional[str] = None, **changes) -> Optional[Dict[str, Any]]:
    before = _get(cur, user_id, todo_id)
    if not before:
        return None
    now = now_local()
    values: Dict[str, Any] = {}
    for k, v in changes.items():
        if k not in EDITABLE_FIELDS or v is None:
            continue
        if k == "title":
            if _clean_title(v):
                values[k] = _clean_title(v)
        elif k == "priority":
            if parse_priority(v):
                values[k] = parse_priority(v)
        elif k == "due_date":
            values[k] = parse_date(v)
        elif k == "due_time":
            values[k] = parse_time(v)
        elif k == "area":
            values[k] = _match_existing(cur, user_id, "area", v) or "Personal"
        elif k == "project":
            values[k] = _match_existing(cur, user_id, "project", v)
        elif k == "status":
            if v in ("todo", "doing", "done", "cancelled"):
                values[k] = v
        elif k == "tags":
            values[k] = _clean_tags(v)
        elif k == "notes":
            values[k] = v[:MAX_NOTES] or None
        elif k == "nudge":
            values[k] = v[:200] or None
        elif k == "kind":
            if v in ("task", "event"):
                values[k] = v
        else:  # remind_before, minutes
            values[k] = max(0, int(v)) if k == "remind_before" else int(v) or None
    if append_note:
        current = values.get("notes", before["notes"])
        values["notes"] = (f"{current}\n{append_note}" if current else append_note)[-MAX_NOTES:]
    if values.get("due_time") and not values.get("due_date", before["due_date"]):
        values["due_date"] = next_at(values["due_time"], now)

    values = {k: v for k, v in values.items() if v != before[k]}
    if "title" in values and "nudge" not in values:
        values["nudge"] = None  # it was written for the old title
    if "kind" in values and changes.get("remind_before") is None:
        usual = {"event": EVENT_LEAD, "task": 0}
        if before["remind_before"] == usual[before["kind"]] != usual[values["kind"]]:  # not one the user chose
            values["remind_before"] = usual[values["kind"]]
    if "status" in values:
        values["completed_at"] = now if values["status"] in ("done", "cancelled") else None
    if {"due_date", "due_time", "remind_before"} & values.keys():
        after = {**before, **values}
        values["remind_at"] = _remind_at(after["due_date"], after["due_time"], after["remind_before"], now)
        values["reminded_at"] = None  # rescheduled: remind again
    elif values.get("status") in OPEN_STATUSES and before["status"] not in OPEN_STATUSES and not before["reminded_at"]:
        # Reopened: a reminder it missed while it was closed is not late, it is over
        values["remind_at"] = _remind_at(before["due_date"], before["due_time"], before["remind_before"], now)
    if not values:
        _log(cur, user_id, todo_id, "noop", None)
        return before
    return _write(cur, user_id, before, values)


def _write(cur, user_id: int, before: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
    values = {**values, "updated_at": now_local()}
    cur.execute(
        f"UPDATE todos SET {', '.join(f'{k} = %s' for k in values)} WHERE id = %s RETURNING *",
        (*values.values(), before["id"]),
    )
    row = cur.fetchone()
    status = values.get("status")
    _log(cur, user_id, before["id"], status if status in ("done", "cancelled") else "update", before, values)
    return row


def repeat_todo(user_id: int, title: str, at: datetime, nudge: Optional[str] = None) -> Dict[str, Any]:
    """The copy of a repeating chore for this time. One still open from before moves along instead of piling up."""
    due = {"due_date": at.date(), "due_time": at.time(), "remind_before": 0, "nudge": nudge}
    old = next((t for t in find_todos(user_id, kind="task", limit=500)
                if t["title"].lower() == _clean_title(title).lower() and not t["habit_id"]
                and (not t["due_date"] or t["due_date"] <= at.date())), None)  # a later one is a plan of its own
    todo = update_todo(user_id, old["id"], **due) if old else add_todo(user_id, title, **due)
    with tx() as cur:  # also when the time has just passed: a late chore is still sent
        cur.execute("UPDATE todos SET remind_at = %s, reminded_at = NULL WHERE id = %s RETURNING *", (at, todo["id"]))
        return cur.fetchone()


def complete_todo(user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    return update_todo(user_id, todo_id, status="done")


def reopen_todo(user_id: int, todo_id: int) -> Optional[Dict[str, Any]]:
    return update_todo(user_id, todo_id, status="todo")


def snooze_todo(user_id: int, todo_id: int, hours: int = 0, days: int = 0) -> Optional[Dict[str, Any]]:
    """
    Moves a task forward. With no due time, +hours counts from now. An event happens when it
    happens, so only its reminder comes again, 10 minutes from now.
    """
    now = now_local()
    with tx() as cur:
        todo = _get(cur, user_id, todo_id)
        if not todo or todo["status"] not in OPEN_STATUSES:
            return todo
        if todo["kind"] == "event":
            return _write(cur, user_id, todo, {"remind_at": now + EVENT_SNOOZE, "reminded_at": None})
        if days:
            base = max(todo["due_date"] or now.date(), now.date())
            return _update(cur, user_id, todo_id, due_date=base + timedelta(days=days))
        base = datetime.combine(todo["due_date"], todo["due_time"]) if todo["due_date"] and todo["due_time"] else now
        new = max(base, now) + timedelta(hours=hours)
        return _update(cur, user_id, todo_id, due_date=new.date(), due_time=new.time().replace(second=0, microsecond=0),
                       remind_before=0)


def delete_todo(user_id: int, todo_id: int) -> bool:
    with tx() as cur:
        before = _get(cur, user_id, todo_id)
        if not before:
            return False
        cur.execute("DELETE FROM todos WHERE id = %s", (todo_id,))
        _log(cur, user_id, todo_id, "delete", before)
    return True


def log_goal(cur, user_id: int, habit_id: int) -> None:
    """Call before changing a goal, so undo can restore its settings and weeks."""
    cur.execute("SELECT per_week, goal_from, minutes, prefer, only_days FROM habits WHERE id = %s", (habit_id,))
    before = dict(cur.fetchone())
    cur.execute("SELECT monday::text, target, called_off::text[], only_days FROM goal_weeks WHERE habit_id = %s", (habit_id,))
    _log(cur, user_id, habit_id, "goal", {**before, "weeks": [dict(w) for w in cur.fetchall()]})


def log_new(cur, user_id: int, what: str, row_id: int) -> None:
    """A new habit or plan draft, which undo deletes. what: 'habit' or 'draft'."""
    _log(cur, user_id, row_id, what, None)


def log_other_change(user_id: int, what: str) -> None:
    """Something undo doesn't cover was changed. Without this, undo would revert the message before it."""
    with tx() as cur:
        _log(cur, user_id, 0, "other", {"what": what})


def last_batch(user_id: int, todo_id: int) -> Optional[str]:
    """The user's latest change to this todo, if it can still be undone."""
    with tx() as cur:
        cur.execute(
            """SELECT batch FROM todo_events WHERE user_id = %s AND todo_id = %s AND NOT undone AND actor = 'user'
               AND action IN ('update', 'done', 'cancelled') AND created_at >= %s ORDER BY id DESC LIMIT 1""",
            (user_id, todo_id, now_local() - UNDO_WINDOW),
        )
        row = cur.fetchone()
    return row and row["batch"]


def undo_last(user_id: int, batch: Optional[str] = None) -> Optional[str]:
    """
    Reverts everything the user's latest message or tap changed, if that was in the last 10 minutes,
    or the given batch. Automatic changes, such as a daily chore appearing, are never undone.
    """
    with tx() as cur:
        if not batch:
            cur.execute(
                """SELECT batch FROM todo_events WHERE user_id = %s AND NOT undone AND actor = 'user'
                   AND batch IS NOT NULL AND created_at >= %s ORDER BY id DESC LIMIT 1""",
                (user_id, now_local() - UNDO_WINDOW),
            )
            row = cur.fetchone()
            if not row:
                return None
            batch = row["batch"]
        else:
            cur.execute(
                """SELECT 1 FROM todo_events a JOIN todo_events b ON b.todo_id = a.todo_id AND b.user_id = a.user_id AND b.id > a.id
                   WHERE a.user_id = %s AND a.batch = %s AND a.action IN ('goal', 'habit') AND NOT a.undone
                     AND b.action = 'goal' AND b.batch <> a.batch AND NOT b.undone LIMIT 1""", (user_id, batch))
            if cur.fetchone():
                return "You changed this plan again after that, so undo the newer change first"
        cur.execute(
            """UPDATE todo_events SET undone = TRUE
               WHERE user_id = %s AND batch = %s AND NOT undone AND created_at >= %s RETURNING *""",
            (user_id, batch, now_local() - UNDO_WINDOW),
        )
        events = sorted(cur.fetchall(), key=lambda e: e["id"], reverse=True)
        results = [r for r in (_revert(cur, user_id, e) for e in events) if r]
    if not events:
        return None
    others = [e["before"]["what"] for e in events if e["action"] == "other"]
    if others:
        results.append(f"Undo doesn't cover this, so tell me what to change: {', '.join(dict.fromkeys(others))}")
    if not results:
        return "The last thing you asked for didn't change any todo, so there's nothing to undo."
    results = list(dict.fromkeys(results))
    return results[0] if len(results) == 1 else f"Undid {len(results)} changes:\n" + "\n".join(f"- {r}" for r in results)


def _revert(cur, user_id: int, event: Dict[str, Any]) -> Optional[str]:
    todo_id, action = event["todo_id"], event["action"]
    if action in ("noop", "other"):
        return None
    if action == "habit":
        cur.execute("DELETE FROM habit_logs WHERE habit_id = %s", (todo_id,))
        cur.execute("DELETE FROM habits WHERE id = %s AND user_id = %s", (todo_id, user_id))
        return None
    if action == "goal":
        goal = dict(event["before"])
        weeks = goal.pop("weeks")
        cur.execute(f"UPDATE habits SET {', '.join(f'{k} = %s' for k in goal)} WHERE id = %s AND user_id = %s",
                    (*goal.values(), todo_id, user_id))
        if not cur.rowcount:
            return "That habit was deleted since, so its goal can't come back"
        cur.execute("DELETE FROM goal_weeks WHERE habit_id = %s", (todo_id,))
        for w in weeks:
            cur.execute("INSERT INTO goal_weeks (habit_id, monday, target, called_off, only_days) VALUES (%s, %s, %s, %s::date[], %s)",
                        (todo_id, w["monday"], w["target"], w["called_off"], w["only_days"]))
        return "The weekly goal is back to what it was"
    if action == "draft":
        cur.execute("DELETE FROM plan_drafts WHERE id = %s AND user_id = %s RETURNING name", (todo_id, user_id))
        row = cur.fetchone()
        return row and f"Dropped the plan I suggested for {row['name']}"
    if action == "create":
        cur.execute("DELETE FROM todos WHERE id = %s AND user_id = %s RETURNING title", (todo_id, user_id))
        row = cur.fetchone()
        return row and f"Removed: {row['title']}"
    before = _from_json(event["before"])
    if action == "delete":
        if before.get("habit_id"):
            cur.execute("SELECT 1 FROM habits WHERE id = %s", (before["habit_id"],))
            if not cur.fetchone():  # deleted since: the todo comes back without the link
                before["habit_id"] = None
        cur.execute(
            f"INSERT INTO todos ({', '.join(before)}) VALUES ({', '.join(['%s'] * len(before))}) ON CONFLICT DO NOTHING",
            list(before.values()),
        )
        return f"Restored: {before['title']}"
    # Only what that change touched, so later automatic changes such as a sent reminder survive
    cols = [c for c in (event["changed"] or before) if c in before and c != "id"]
    cur.execute(
        f"UPDATE todos SET {', '.join(f'{c} = %s' for c in cols)} WHERE id = %s AND user_id = %s",
        (*[before[c] for c in cols], todo_id, user_id),
    )
    if not cur.rowcount:
        return None
    verb = {"done": "Not done after all", "cancelled": "Reopened"}.get(action, "Changed back")
    return f"{verb}: {before['title']}"


# --- reminder delivery ---------------------------------------------------------

_REMINDABLE = """t.status IN ('todo', 'doing') AND t.reminded_at IS NULL AND t.remind_at IS NOT NULL
    AND u.telegram_id = ANY(%(allowed)s)
    AND GREATEST(t.remind_at, t.due_date + COALESCE(t.due_time, '00:00')) >=
        %(now)s - CASE WHEN t.kind = 'event' THEN %(event_grace)s ELSE %(task_grace)s END"""


def _remind_params() -> Dict[str, Any]:
    now = now_local()
    return {"now": now, "allowed": list(ALLOWED_CHAT_IDS), "event_grace": EVENT_GRACE,
            "task_grace": TASK_GRACE, "until": now + LEASE}


def claim_reminder(todo_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """
    Takes one due reminder, with the user's chat ID, on a short lease. If the server dies before
    reminder_sent() is called, the lease runs out and a later tick sends it.
    """
    with tx() as cur:
        cur.execute(
            f"""UPDATE todos SET claimed_until = %(until)s FROM users u
                WHERE u.id = todos.user_id AND todos.id = (
                    SELECT t.id FROM todos t JOIN users u ON u.id = t.user_id
                    WHERE {_REMINDABLE} AND t.remind_at <= %(now)s
                      AND (t.claimed_until IS NULL OR t.claimed_until < %(now)s)
                      AND (%(id)s::int IS NULL OR t.id = %(id)s)
                    ORDER BY t.remind_at LIMIT 1 FOR UPDATE OF t SKIP LOCKED)
                RETURNING todos.*, u.telegram_id""",
            {**_remind_params(), "id": todo_id},
        )
        return cur.fetchone()


def reminder_sent(todo: Dict[str, Any]) -> None:
    """Marks it sent, unless it was rescheduled while the message was on its way."""
    with tx() as cur:
        cur.execute(
            """UPDATE todos SET claimed_until = NULL,
                   reminded_at = CASE WHEN remind_at = %s THEN %s ELSE reminded_at END WHERE id = %s""",
            (todo["remind_at"], now_local(), todo["id"]),
        )


def next_due_at() -> Optional[datetime]:
    """The earliest moment a reminder is due, which may be in the past. Leased ones count from the end of the lease."""
    with tx() as cur:
        cur.execute(
            f"""SELECT min(GREATEST(t.remind_at, COALESCE(t.claimed_until, t.remind_at))) AS at
                FROM todos t JOIN users u ON u.id = t.user_id WHERE {_REMINDABLE}""",
            _remind_params(),
        )
        return cur.fetchone()["at"]
