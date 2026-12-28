"""Connects the planner to the user's data: free time, weekly goals, and what a changed day upsets.

A weekly goal ("gym 4 times") is a habit with a target, for every week or agreed for one week. Its
sessions are todos with habit_id. A plan is first a row in plan_drafts: the sessions to add, the ones
to drop and the goal to set. Nothing else changes until the user accepts it. A change asked for before
that ("make it mornings") starts from the draft.

Results for the model may hold '_ui', cards the app shows under the reply, see handlers.py."""
from collections import Counter
from datetime import date, datetime, timedelta
from math import ceil
from typing import Any, Dict, Iterable, List, Optional, Set

from psycopg2.extras import Json

from app import planner
from app.config import ALLOWED_CHAT_IDS, now_local
from app.dates import days_label, monday_of, parse_days, past_days, runs_on
from app.db_service import tx
from app.services import calendar_service, habit_service, routine_service, todo_service

BUFFER = 30        # minutes kept free on each side of a session, for getting there and back
SESSION_LEAD = 30  # minutes of warning before a session
MAX_FITS = 5
DRAFT_LIFE = timedelta(days=2)  # after that an unanswered plan holds no time and isn't mentioned, but its card still works
OPEN = todo_service.OPEN_STATUSES
# "no office" already says why a day is light, so "lightest day" is only for the model
REASONS = {"free": "nothing on then", "lightest day": None}


# --- the user's days -----------------------------------------------------------

def load_days(user_id: int, first: date, count: int, now: datetime, without: Iterable[int] = (),
              extra: Iterable[planner.Item] = ()) -> List[planner.Day]:
    """
    Each day's busy and free time. without leaves out some todos, extra adds things that aren't todos.
    Appointments from the iPhone calendar count too.
    """
    dates = [first + timedelta(days=n) for n in range(count)]
    today = now.date()
    with tx() as cur:
        cur.execute("SELECT * FROM routine WHERE user_id = %s", (user_id,))
        routine = [planner.Routine(r["name"], r["kind"], r["days"], r["start_time"], r["end_time"]) for r in cur.fetchall()]
        cur.execute("SELECT * FROM day_exceptions WHERE user_id = %s AND day BETWEEN %s AND %s",
                    (user_id, first - timedelta(days=1), dates[-1]))
        exceptions = {r["day"]: planner.DayException(r["kind"], r["start_time"], r["end_time"]) for r in cur.fetchall()}
        cur.execute(
            """SELECT * FROM todos WHERE user_id = %s AND status IN ('todo', 'doing') AND NOT id = ANY(%s)
               AND (due_date BETWEEN %s AND %s OR (due_date < %s AND kind = 'task' AND habit_id IS NULL))""",
            (user_id, list(without), first - timedelta(days=1), dates[-1], today),
        )
        items = list(extra)
        for t in cur.fetchall():
            if t["kind"] == "task" and not t["habit_id"] and t["due_date"] < today:  # overdue: it is today's work now
                items.append(planner.Item(t["id"], today, None, "task", t["minutes"]))
            else:
                items.append(planner.Item(t["id"], t["due_date"], t["due_time"], t["kind"], t["minutes"], t["habit_id"]))
    for e in calendar_service.find(user_id, first, dates[-1]):
        if e["busy"]:
            start, end = calendar_service.span(e)
            items.append(planner.Item(0, start.date(), start.time(), "event", ceil((end - start).total_seconds() / 60)))
    return [planner.day_view(d, routine, exceptions, items, now) for d in dates]


def _hours(minutes: int) -> str:
    return f"{round(minutes / 60)}h" if minutes >= 60 else f"{max(0, minutes)}m"


def _spans(day: planner.Day, at_least: int = 30) -> str:
    spans = [(a, b) for a, b in day.free if b - a >= timedelta(minutes=at_least)]
    return ", ".join(f"{a:%H:%M}-{b:%H:%M}" for a, b in spans) or "nothing"


def _work(day: planner.Day, hours_known: bool = True) -> str:
    if day.kind == "away":
        return "away"
    return f"work until {day.work_end:%H:%M}" if day.work_end else "no work" if hours_known else "work hours unknown"


def _too_full(day: planner.Day) -> bool:
    return day.todo_minutes > day.free_minutes


def day_public(day: planner.Day) -> Dict[str, Any]:
    return {"day": f"{day.day:%a %d %b}", "work": _work(day), "free": _spans(day)}


def week_lines(user_id: int, now: datetime) -> List[str]:
    """Usual hours, today, then a line for each of the next six days."""
    days = load_days(user_id, now.date(), 7, now)
    routine = routine_service.list_routine(user_id)
    known = any(r["kind"] == "work" for r in routine)
    lines = ["Usual hours: " + ("; ".join(
        f"{r['name']} {days_label(r['days'])} {r['start_time']:%H:%M}-{r['end_time']:%H:%M}" for r in routine) or "not known yet")]
    today = days[0]
    need = f"; todos need about {_hours(today.todo_minutes)}" if today.todo_minutes else ""
    lines.append(f"Today ({today.day:%a}): {_work(today, known)}; free {_spans(today)}{need}{', more than fits' if _too_full(today) else ''}")
    lines += [f"{d.day:%a}: {_work(d, known)}, {_hours(d.free_minutes)} free{', too full' if _too_full(d) else ''}" for d in days[1:]]
    return lines


def context(user_id: int) -> str:
    """What every prompt says about the coming week, so the model never works out free time itself."""
    now = now_local()
    hours, today, *rest = week_lines(user_id, now)
    if hours.endswith("not known yet"):
        hours += ". If it matters for planning, ask when they work, then set_routine."
    lines = [hours, today, " | ".join(rest)]
    lines += [f"Goal: {line}" for line in goal_lines(user_id, with_ids=True)]
    for d in _drafts(user_id):
        if d["sessions"]:
            lines.append(f"Plan offered, not accepted yet: {d['name']} " + ", ".join(f"{s:%a %d %b %H:%M}" for s in _starts(d)))
    return "\n".join(lines)


def goal_lines(user_id: int, with_ids: bool = False) -> List[str]:
    today = now_local().date()
    lines = []
    for goal in habit_service.list_habits(user_id):
        name = goal["name"] + (f" (habit ID {goal['id']})" if with_ids else "")
        if goal["target"]:
            planned = len(_upcoming(user_id, goal["id"], today))
            short = goal["target"] - goal["done_this_week"] - planned
            lines.append(f"{name} {goal['done_this_week']} of {goal['target']} done this week, {planned} planned"
                         + (f", {short} still to plan" if short > 0 else ""))
        elif goal["target"] == 0:
            lines.append(f"{name} skipped this week")
    return lines


def fits(user_id: int, day: date) -> Dict[str, Any]:
    """Open todos that fit in the day's free time, most pressing first. On a day off, work is left out."""
    now = now_local()
    view = load_days(user_id, day, 1, now)[0]
    todos = [t for t in todo_service.find_todos(user_id, kind="task") if not t["due_time"] or t["due_date"] == day]
    left_out = [t for t in todos if t["area"].lower() == "work" and view.kind != "work"]
    week = todo_service.week_end(day)
    todos = [t for t in todos if t not in left_out and
             (not t["due_date"] or t["due_date"] <= week or t["priority"] <= 2)]
    todos.sort(key=lambda t: (t["priority"] != 1, t["due_date"] or date.max, t["priority"], t["id"]))
    room, chosen = view.free_minutes // 2, []
    for t in todos:
        need = 0 if t["due_time"] else t["minutes"] or planner.UNTIMED_MIN
        if len(chosen) < MAX_FITS and need <= room:
            room -= need
            chosen.append({"id": t["id"], "title": t["title"]})
    return {"fits": chosen, "work_todos_left_out": len(left_out)}


def spread(user_id: int, items: List[Dict[str, Any]], a_day: Optional[int] = None) -> List[date]:
    """
    A day of the coming days up to Sunday for each item, which has minutes and area. The least loaded day gets the
    next one, so a week fills up evenly. a_day: minutes the user has each day. Work goes on work days if there are any.
    """
    now = now_local()
    first = now.date() + timedelta(days=1) if week_is_over(now) else now.date()
    offered = [i for d in _drafts(user_id) for i in _items(_starts(d), d["goal"]["minutes"])]
    days = load_days(user_id, first, 7 - first.weekday(), now, extra=offered)
    days = [d for d in days if d.kind != "away"] or days
    used = Counter({d.day: d.todo_minutes for d in days})
    for i in offered:
        used[i.day] += i.minutes
    chosen = []
    for item in items:
        need = item["minutes"] or planner.UNTIMED_MIN
        fitting = [d for d in days if d.kind == "work"] if (item["area"] or "").lower() == "work" else []

        def cost(d):
            room = min(d.free_minutes, a_day or d.free_minutes)
            return used[d.day] + need > room, used[d.day] / max(room, 1), d.day
        day = min(fitting or days, key=cost).day
        used[day] += need
        chosen.append(day)
    return chosen


# --- drafts ------------------------------------------------------------------------

def _sessions(user_id: int, habit_id: Optional[int], monday: date) -> List[Dict[str, Any]]:
    """The goal's open sessions in that week."""
    with tx() as cur:
        cur.execute(
            """SELECT * FROM todos WHERE user_id = %s AND habit_id = %s AND status IN ('todo', 'doing')
               AND due_date BETWEEN %s AND %s ORDER BY due_date, due_time""",
            (user_id, habit_id, monday, monday + timedelta(days=6)),
        )
        return cur.fetchall()


def _upcoming(user_id: int, habit_id: int, today: date) -> List[Dict[str, Any]]:
    return [t for t in _sessions(user_id, habit_id, monday_of(today)) if t["due_date"] >= today]


def _is_over(session: Dict[str, Any], now: datetime) -> bool:
    return bool(session["due_time"]) and \
        datetime.combine(session["due_date"], session["due_time"]) + timedelta(minutes=session["minutes"] or 60) <= now


def _drafts(user_id: int) -> List[Dict[str, Any]]:
    now = now_local()
    with tx() as cur:
        cur.execute("SELECT * FROM plan_drafts WHERE user_id = %s AND monday > %s AND created_at >= %s ORDER BY id",
                    (user_id, now.date() - timedelta(days=7), now - DRAFT_LIFE))
        return cur.fetchall()


def _starts(draft: Dict[str, Any]) -> List[datetime]:
    return [datetime.fromisoformat(s) for s in draft["sessions"]]


def _items(starts: Iterable[datetime], minutes: int) -> List[planner.Item]:
    """Times that are spoken for but aren't todos yet."""
    return [planner.Item(0, s.date(), s.time(), "task", minutes) for s in starts]


def _same_name(a: str, b: str) -> bool:
    return todo_service.key_words(a) == todo_service.key_words(b)


def _find_habit(user_id: int, name: str) -> Optional[Dict[str, Any]]:
    return next((h for h in habit_service.list_habits(user_id) if _same_name(h["name"], name)), None)


def _settings(habit: Dict[str, Any], monday: date) -> Dict[str, Any]:
    """How the user likes to do it, in that week."""
    return {"minutes": habit["minutes"], "prefer": habit["prefer"], "only_days": habit_service.only_days(habit, monday)}


def propose(user_id: int, name: str, times: int, week: Optional[str] = None, repeats: Optional[bool] = None, minutes: Optional[int] = None,
            prefer: Optional[str] = None, only_days: Optional[str] = None, done_days: Optional[str] = None) -> Dict[str, Any]:
    """
    Drafts a weekly goal. times is the week's whole target, counting what is done; 0 calls it off.
    week: this or next. repeats: for every week from then on. None for either means whatever the user
    is already talking about: the open draft, else the existing goal.
    """
    now = now_local()
    name = todo_service.key_words(name) and " ".join(name.split())[:60]
    if not name:
        raise ValueError("What is it for? A name is needed, e.g. Gym.")
    if not 0 <= times <= 7:
        raise ValueError("At most one session a day, so 7 a week.")
    if minutes is not None and not 10 <= minutes <= 480:
        raise ValueError("A session can be 10 to 480 minutes.")
    habit = _find_habit(user_id, name)
    if times == 0:
        return _call_off(user_id, name, habit, week, bool(repeats))
    over = week_is_over(now) and not done_days
    if over and week == "this":
        week = "next"
    drafts = [d for d in _drafts(user_id) if _same_name(d["name"], name)]
    open_draft = drafts[-1] if drafts else None

    this_monday = monday_of(now.date())
    next_monday = this_monday + timedelta(days=7)
    if week:
        monday = next_monday if week == "next" else this_monday
        open_draft = next((d for d in drafts if d["monday"] == monday), open_draft)
    elif open_draft:
        monday = open_draft["monday"]
    else:
        monday = next_monday if over or habit and _on_to_next_week(user_id, habit, now) else this_monday
    if repeats is None:
        if open_draft:
            repeats = open_draft["repeats"]
        elif week:
            repeats = False
        else:  # a change to a week that is an exception stays one
            repeats = bool(habit and habit["per_week"]) and habit_service.target(habit, monday) in (None, habit["per_week"])

    base = open_draft["goal"] if open_draft and open_draft["monday"] == monday else _settings(habit, monday) if habit \
        else open_draft["goal"] if open_draft else {"minutes": 60, "prefer": "any", "only_days": None}
    allowed = parse_days(only_days) if only_days else base["only_days"]
    goal = {"target": times, "minutes": minutes or base["minutes"], "prefer": prefer or base["prefer"],
            "only_days": None if allowed == "daily" else allowed}
    if habit and only_days:
        _allow_again(user_id, habit["id"], monday, goal["only_days"])
    done = {d for d in past_days(done_days, now.date()) if monday_of(d) == monday}
    if habit:
        for day in done:
            logged = log_done(user_id, habit, day)
            if logged["success"] and "todo" not in logged:  # a completed session can be undone, a log can't
                todo_service.log_other_change(user_id, "the habit log")
    elif open_draft:
        done |= {d for d in map(date.fromisoformat, open_draft["done_days"]) if monday_of(d) == monday}
    draft = {
        "name": habit["name"] if habit else open_draft["name"] if open_draft else name[:1].upper() + name[1:],
        "habit_id": habit and habit["id"], "monday": monday, "goal": goal, "repeats": repeats,
        # New times are only picked for sessions already agreed if the user changed what suits them
        "fresh": bool(habit) and any(goal[k] != v for k, v in _settings(habit, monday).items()),
        "done_days": [] if habit else sorted(str(d) for d in done),
    }
    result = _draft(user_id, draft, now)
    if repeats and monday == this_monday and not result["offered"] and result["could_not_fit"]:
        result = _draft(user_id, {**draft, "monday": next_monday}, now)  # nothing left this week, so start with the next
    return result


def _on_to_next_week(user_id: int, habit: Dict[str, Any], now: datetime) -> bool:
    """Whether an unnamed week means the next one: it has a plan, and this week is over or as good as over."""
    next_monday = monday_of(now.date()) + timedelta(days=7)
    if not _sessions(user_id, habit["id"], next_monday) and next_monday not in habit["weeks"]:
        return False
    return now.weekday() == 6 or not _upcoming(user_id, habit["id"], now.date())


def _allow_again(user_id: int, habit_id: int, monday: date, only_days: Optional[str]) -> None:
    """Naming a day takes back having called it off."""
    with tx() as cur:
        cur.execute("SELECT called_off FROM goal_weeks WHERE habit_id = %s AND monday = %s", (habit_id, monday))
        row = cur.fetchone()
        if row and row["called_off"]:
            cur.execute("UPDATE goal_weeks SET called_off = %s::date[] WHERE habit_id = %s AND monday = %s",
                        ([d for d in row["called_off"] if only_days and not runs_on(only_days, d)], habit_id, monday))


def _draft(user_id: int, draft: Dict[str, Any], now: datetime, automatic: bool = False) -> Dict[str, Any]:
    """
    Works out the sessions, saves them as the goal's only draft for that week and returns them with a card to accept it.
    automatic: not something the user asked for, so it only fills gaps and never drops a session.
    """
    goal, monday, habit_id = draft["goal"], draft["monday"], draft["habit_id"]
    habit = habit_service.get_habit(user_id, habit_id) if habit_id else None
    current = _sessions(user_id, habit_id, monday)
    done = {date.fromisoformat(d) for d in draft["done_days"]}
    done |= {d for d in habit_service.done_dates(user_id).get(habit_id, set()) if monday_of(d) == monday}
    upcoming = [t for t in current if t["due_date"] >= now.date()]
    kept = upcoming if automatic else [] if draft["fresh"] else upcoming[:max(0, goal["target"] - len(done))]
    others = [d for d in _drafts(user_id) if not _same_name(d["name"], draft["name"])]
    spoken_for = [i for d in others for i in _items(_starts(d), d["goal"]["minutes"])]
    called_off = set(habit["weeks"][monday]["called_off"]) if habit and monday in habit["weeks"] else set()

    days = load_days(user_id, monday, 7, now, without=[t["id"] for t in current if t not in kept], extra=spoken_for)
    plan = planner.plan(days, goal["target"], goal["minutes"], now, goal["prefer"], BUFFER, done=done,
                        kept={t["due_date"] for t in kept} - done, avoid=called_off, allowed=_allowed(goal))
    starts = {s.start for s in plan.sessions}
    unchanged = [t for t in current if t not in kept and t["due_time"] and t["minutes"] == goal["minutes"]
                 and datetime.combine(t["due_date"], t["due_time"]) in starts]
    kept = kept + unchanged
    sessions = [s for s in plan.sessions if s.start not in {datetime.combine(t["due_date"], t["due_time"]) for t in unchanged}]
    drop = [t for t in current if t not in kept]
    freed = [t for t in drop if t in upcoming]

    result = {
        "goal": f"{draft['name']} {goal['target']} times", "already_done": len(done),
        "already_planned": [f"{t['due_date']:%a}" for t in kept],
        "offered": [{"when": f"{s.start:%a %d %b %H:%M}", "why": ", ".join(s.why)} for s in sessions],
        "could_not_fit": plan.short_by,
        "days_not_used": {f"{d:%a}": why for d, why in plan.skipped.items() if why not in ("done", "planned", "past")},
    }
    if plan.short_by and len(freed) > len(sessions):  # worse than what is planned now
        return {**result, "offered": [], "status": "Nothing changed: that would leave fewer sessions than are planned now."}
    with tx() as cur:
        _delete_drafts(cur, user_id, draft["name"], monday, draft["repeats"])
        if not sessions and not freed:
            if plan.short_by or automatic:
                return {**result, "status": "Nothing to offer, no free time left that week."}
            # Only the number or the wording changed, there is nothing to confirm
            _apply(cur, user_id, {**draft, "sessions": [], "drop_ids": [t["id"] for t in drop]}, now)
            return {**result, "status": "Saved. That week is already covered."}
        cur.execute(
            """INSERT INTO plan_drafts (user_id, habit_id, name, monday, goal, repeats, fresh, done_days, sessions, drop_ids, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (user_id, habit_id, draft["name"], monday, Json(goal), draft["repeats"], draft["fresh"], Json(draft["done_days"]),
             Json([s.start.isoformat() for s in sessions]), [t["id"] for t in drop], now),
        )
        draft_id = cur.fetchone()["id"]
        todo_service.log_new(cur, user_id, "draft", draft_id)

    head = f"🗓 *{draft['name']}*, {goal['target']}x {_week_name(draft, now)}" \
        + (f" · {len(done)} done" if done else "") + (f" · {len(kept)} already planned" if kept else "")
    lines = []
    for s in sessions:
        why = [w for w in (REASONS.get(w, w) for w in s.why) if w]
        lines.append(f"*{s.start:%a %d %b · %H:%M}* · {', '.join(why)}")
    if freed:
        lines.append("Drops " + ", ".join(f"{t['due_date']:%a} {t['due_time']:%H:%M}" for t in freed if t["due_time"]))
    if plan.short_by:
        lines.append(f"⚠️ {plan.short_by} more won't fit that week")
    card = {"draft_id": draft_id, "card": "\n".join([head, *lines]), "keyboard": {"inline_keyboard": [[
        {"text": "Update my plan" if freed else "Add to my todos", "callback_data": f"p:a:{draft_id}", "style": "success"},
        {"text": "No thanks", "callback_data": f"p:x:{draft_id}"},
    ]]}}
    return {**result, "status": "Shown with buttons, not saved yet.", "_ui": [card]}


def _week_name(draft: Dict[str, Any], now: datetime) -> str:
    this = draft["monday"] == monday_of(now.date())
    if draft["repeats"]:
        return "every week" if this else f"every week from {draft['monday']:%d %b}"
    return "this week" if this else "next week"


def _allowed(goal: Dict[str, Any]) -> Optional[Set[str]]:
    return set(goal["only_days"].split(",")) if goal["only_days"] else None


def live_drafts(user_id: int, ids: Iterable[int]) -> Set[int]:
    """Those that can still be accepted."""
    with tx() as cur:
        cur.execute("SELECT id FROM plan_drafts WHERE user_id = %s AND id = ANY(%s)", (user_id, list(ids)))
        return {r["id"] for r in cur.fetchall()}


def _delete_drafts(cur, user_id: int, name: str, monday: Optional[date] = None, repeats: bool = False) -> int:
    """The goal's draft for that week, or for all weeks. repeats: also one for every week from another week on, there is one such goal."""
    cur.execute("SELECT id, name, monday, repeats FROM plan_drafts WHERE user_id = %s", (user_id,))
    ids = [d["id"] for d in cur.fetchall() if _same_name(d["name"], name)
           and (not monday or d["monday"] == monday or repeats and d["repeats"])]
    cur.execute("DELETE FROM plan_drafts WHERE id = ANY(%s)", (ids,))
    return len(ids)


def _set_week(cur, habit_id: int, monday: date, target: int) -> None:
    cur.execute("""INSERT INTO goal_weeks (habit_id, monday, target) VALUES (%s, %s, %s)
                   ON CONFLICT (habit_id, monday) DO UPDATE SET target = EXCLUDED.target""", (habit_id, monday, target))


def accept(user_id: int, draft_id: int) -> Dict[str, Any]:
    """
    Applies a draft, all of it or nothing. {} if it was already used or replaced. If one of its times
    is taken by now, nothing changes and the result is a new draft, under 'redraft'.
    """
    now = now_local()
    with tx() as cur:
        cur.execute("DELETE FROM plan_drafts WHERE id = %s AND user_id = %s RETURNING *", (draft_id, user_id))
        draft = cur.fetchone()
        if not draft:
            return {}
        if not draft["habit_id"]:  # it may have been created since
            habit = _find_habit(user_id, draft["name"])
            draft = {**draft, "habit_id": habit and habit["id"]}
        if _still_free(user_id, draft, now):
            return _apply(cur, user_id, draft, now)
    return {"redraft": _draft(user_id, dict(draft), now)}


def _still_free(user_id: int, draft: Dict[str, Any], now: datetime) -> bool:
    """Whether every time in the draft is free, and the week still needs that many."""
    starts = _starts(draft)
    views = {d.day: d for d in load_days(user_id, draft["monday"], 7, now, without=draft["drop_ids"])}
    taken = {t["due_date"] for t in _sessions(user_id, draft["habit_id"], draft["monday"])
             if t["id"] not in draft["drop_ids"] and t["due_date"] >= now.date()}
    taken |= {d for d in habit_service.done_dates(user_id).get(draft["habit_id"], set()) if monday_of(d) == draft["monday"]}
    if starts and len(taken) + len(starts) > draft["goal"]["target"]:
        return False
    return all(s > now and s.date() not in taken and not planner.clashes(views[s.date()], s, draft["goal"]["minutes"], 0)
               for s in starts)


def _apply(cur, user_id: int, draft: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    goal, monday, habit_id = draft["goal"], draft["monday"], draft["habit_id"]
    if habit_id:
        todo_service.log_goal(cur, user_id, habit_id)
    else:
        cur.execute("INSERT INTO habits (user_id, name, frequency) VALUES (%s, %s, 'goal') RETURNING id", (user_id, draft["name"]))
        habit_id = cur.fetchone()["id"]
        todo_service.log_new(cur, user_id, "habit", habit_id)
    for day in draft["done_days"]:
        cur.execute("INSERT INTO habit_logs (habit_id, logged_at) VALUES (%s, %s) ON CONFLICT DO NOTHING", (habit_id, day))

    cur.execute("UPDATE habits SET minutes = %s, prefer = %s WHERE id = %s RETURNING *", (goal["minutes"], goal["prefer"], habit_id))
    old = cur.fetchone()
    _set_week(cur, habit_id, monday, goal["target"])
    if draft["repeats"]:
        this_monday = monday_of(now.date())
        if old["per_week"] and old["goal_from"] <= this_monday < monday:  # a change from next week on leaves this one as it was
            cur.execute("""INSERT INTO goal_weeks (habit_id, monday, target, only_days) VALUES (%s, %s, %s, %s)
                           ON CONFLICT (habit_id, monday) DO UPDATE SET only_days = COALESCE(goal_weeks.only_days, EXCLUDED.only_days)""",
                        (habit_id, this_monday, old["per_week"], old["only_days"] or "daily"))
        cur.execute("UPDATE habits SET per_week = %s, only_days = %s, goal_from = LEAST(goal_from, %s) WHERE id = %s",
                    (goal["target"], goal["only_days"], monday, habit_id))
        # Weeks planned ahead follow the goal, unless they were agreed to be different
        cur.execute("UPDATE goal_weeks SET target = %s WHERE habit_id = %s AND monday > %s AND target = %s", (goal["target"], habit_id, monday, old["per_week"]))
    cur.execute("UPDATE goal_weeks SET only_days = %s WHERE habit_id = %s AND monday = %s",
                (None if draft["repeats"] else goal["only_days"] or "daily", habit_id, monday))
    cur.execute("SELECT id FROM todos WHERE id = ANY(%s) AND status IN ('todo', 'doing')", (draft["drop_ids"],))
    for row in cur.fetchall():
        todo_service._update(cur, user_id, row["id"], status="cancelled")
    starts = _starts(draft)
    for s in starts:
        todo_service._insert(cur, user_id, title=draft["name"], area="Personal", kind="task", due_date=s.date(), due_time=s.time(),
                             minutes=goal["minutes"], habit_id=habit_id, remind_before=SESSION_LEAD,
                             remind_at=todo_service._remind_at(s.date(), s.time(), SESSION_LEAD, now))
    return {"added": len(starts), "habit_id": habit_id}


def decline(user_id: int, draft_id: int) -> bool:
    with tx() as cur:
        cur.execute("DELETE FROM plan_drafts WHERE id = %s AND user_id = %s", (draft_id, user_id))
        return cur.rowcount > 0


def _call_off(user_id: int, name: str, habit: Optional[Dict[str, Any]], week: Optional[str], for_good: bool) -> Dict[str, Any]:
    """Skips one week or ends the goal. Without a week it is the first one that has something left: this one, else the next."""
    now = now_local()
    today = now.date()
    this_monday = monday_of(today)
    next_monday = this_monday + timedelta(days=7)
    left = {this_monday: [t for t in _upcoming(user_id, habit["id"], today) if not _is_over(t, now)], next_monday: _sessions(user_id, habit["id"], next_monday)} if habit else {}
    offered = {d["monday"] for d in _drafts(user_id) if _same_name(d["name"], name)}
    monday = {"this": this_monday, "next": next_monday}.get(week) or next(
        (m for m in (this_monday, next_monday) if left.get(m) or m in offered), this_monday)
    if not week and not for_good and monday == next_monday and habit and habit_service.target(habit, this_monday) == 0:
        return {"success": True, "message": f"{habit['name']} is already off for this week. Next week's plan still stands. "  # models repeat calls
                                            "If the user means that one, call this again with week next."}
    label = "this week" if monday == this_monday else "next week"
    concerned = [this_monday, next_monday] if for_good else [monday]
    has_goal = bool(habit) and any(habit["per_week"] or habit_service.target(habit, m) or left[m] for m in concerned)

    with tx() as cur:
        dropped = _delete_drafts(cur, user_id, name, monday if has_goal and not for_good or week else None)
        if not has_goal:
            return {"success": bool(dropped), "message": "Dropped the plan that was offered." if dropped else "There is no such weekly goal."}
        if dropped and left[monday] and not week and not for_good:  # "no" to a changed plan is not a "no" to the one they had
            return {"success": True, "message": f"Dropped the new plan. The sessions already planned for {label} stay. "
                                                "If the user wants those off too, call this again."}
        todo_service.log_goal(cur, user_id, habit["id"])
        if for_good:
            cur.execute("UPDATE habits SET per_week = NULL, goal_from = NULL WHERE id = %s", (habit["id"],))
            cur.execute("DELETE FROM goal_weeks WHERE habit_id = %s AND monday >= %s", (habit["id"], this_monday))
        else:
            _set_week(cur, habit["id"], monday, 0)
        cur.execute("SELECT id FROM todos WHERE habit_id = %s AND status IN ('todo', 'doing') AND due_date BETWEEN %s AND %s",
                    (habit["id"], today if for_good else max(today, monday), date.max if for_good else monday + timedelta(days=6)))
        ids = [r["id"] for r in cur.fetchall()]
        for i in ids:
            todo_service._update(cur, user_id, i, status="cancelled")
    if for_good:
        return {"success": True, "message": f"{habit['name']} goal dropped.", "sessions_cancelled": len(ids)}
    message = f"{habit['name']} is off for {label}" + (", and goes on after that." if habit["per_week"] else ".")
    if monday == this_monday and left[next_monday]:
        message += " Next week's sessions still stand."
    return {"success": True, "message": message, "sessions_cancelled": len(ids),
            "tell_user": "Say which week is off and what goes on, so they can correct it."}


def _goal_draft(habit: Dict[str, Any], monday: date) -> Dict[str, Any]:
    """A draft that fills the week up to what was already agreed for it."""
    return {"name": habit["name"], "habit_id": habit["id"], "monday": monday, "repeats": False, "fresh": False, "done_days": [],
            "goal": {"target": habit_service.target(habit, monday), **_settings(habit, monday)}}


def make_up(user_id: int, session: Dict[str, Any]) -> Dict[str, Any]:
    """After a session was called off: another day for it in its own week, but none the user has called off."""
    now = now_local()
    habit = habit_service.get_habit(user_id, session["habit_id"]) if session["habit_id"] else None
    monday = session["due_date"] and monday_of(session["due_date"])
    agreed = habit and monday and habit_service.target(habit, monday)
    if not agreed or monday < monday_of(now.date()):
        return {}
    with tx() as cur:
        todo_service.log_goal(cur, user_id, habit["id"])
        _set_week(cur, habit["id"], monday, agreed)
        cur.execute("UPDATE goal_weeks SET called_off = array_append(called_off, %s) WHERE habit_id = %s AND monday = %s",
                    (session["due_date"], habit["id"], monday))
    result = _draft(user_id, _goal_draft(habit, monday), now, automatic=True)
    return {"instead": result["offered"], "_ui": result["_ui"]} if result.get("_ui") else {}


def log_done(user_id: int, habit: Dict[str, Any], day: date) -> Dict[str, Any]:
    """The user did it on this day. Completes that day's planned session, or logs it and offers to drop a spare one."""
    planned = next((t for t in _sessions(user_id, habit["id"], monday_of(day)) if t["due_date"] == day), None)
    if planned:
        return {"success": True, "todo": todo_service.to_public(todo_service.complete_todo(user_id, planned["id"]))}
    if not habit_service.log_habit(user_id, habit["id"], day):
        return {"success": False, "message": f"{habit['name']} was already logged for {day:%a}."}
    return {"success": True, "message": f"Logged {habit['name']} for {day:%a}.", **_surplus(user_id, habit["id"])}


def _surplus(user_id: int, habit_id: int) -> Dict[str, Any]:
    """Offers to drop the last planned session if the week's target is covered without it."""
    goal = habit_service.get_habit(user_id, habit_id)
    planned = _upcoming(user_id, habit_id, now_local().date())
    if not goal or not goal["target"] or not planned or goal["done_this_week"] + len(planned) <= goal["target"]:
        return {}
    last = planned[-1]
    when = f"{last['due_date']:%a} {last['due_time']:%H:%M}" if last["due_time"] else f"{last['due_date']:%a}"
    return {"more_planned_than_needed": when, "_ui": [{
        "card": f"That's one more *{goal['name']}* than the {goal['target']} you planned. {when} could go.",
        "keyboard": {"inline_keyboard": [[{"text": f"Drop {when}", "callback_data": f"p:d:{last['id']}", "style": "primary"},
                                          {"text": "Keep it", "callback_data": "p:k:0"}]]}}]}


def week_is_over(now: datetime) -> bool:
    """On Sunday evening, plans are about the next week."""
    return now.weekday() == 6 and now.hour >= 18


def goal_users() -> List[tuple]:
    """(user_id, chat_id) of users with an 'every week' goal, on Sunday evening. Empty at any other time."""
    now = now_local()
    if now.weekday() != 6 or now.hour < 19:  # not before the question about the week
        return []
    with tx() as cur:
        cur.execute(
            """SELECT DISTINCT u.id, u.telegram_id FROM users u JOIN habits h ON h.user_id = u.id
               WHERE h.per_week IS NOT NULL AND u.telegram_id = ANY(%s)""",
            (list(ALLOWED_CHAT_IDS),),
        )
        return [(r["id"], r["telegram_id"]) for r in cur.fetchall()]


def next_week_offers(user_id: int) -> List[Dict[str, Any]]:
    """A draft of next week for each 'every week' goal not offered yet. Call offer_made() once it is sent, or decline() if it could not be."""
    now = now_local()
    monday = monday_of(now.date()) + timedelta(days=7)
    offers = []
    already = [d["name"] for d in _drafts(user_id) if d["monday"] == monday]  # the user is planning it already
    for goal in habit_service.list_habits(user_id):
        if not goal["per_week"] or not habit_service.target(goal, monday) or (goal["offered_week"] or date.min) >= monday \
                or any(_same_name(goal["name"], name) for name in already):
            continue
        cards = _draft(user_id, _goal_draft(goal, monday), now, automatic=True).get("_ui")
        if cards:
            offers.append({**cards[0], "habit_id": goal["id"]})
        else:
            offer_made(goal["id"])
    return offers


def offer_made(habit_id: int) -> None:
    monday = monday_of(now_local().date()) + timedelta(days=7)
    with tx() as cur:
        cur.execute("UPDATE habits SET offered_week = %s WHERE id = %s", (monday, habit_id))


# --- when a day changes ----------------------------------------------------------

def after_change(user_id: int, days: Iterable[date], changed: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    What no longer works on these days: sessions, each with a new time to offer, appointments on days
    away, and overlaps with the todo that changed. Nothing moves without a tap.
    """
    now = now_local()
    days = sorted({d for d in days if d >= now.date()})
    if not days:
        return {}
    todos = [t for t in todo_service.find_todos(user_id, limit=500) if t["due_date"] in days and t["due_time"]]
    out, buttons, lines, offered = [], [], [], []
    for t in [t for t in todos if t["habit_id"]]:
        start, minutes = datetime.combine(t["due_date"], t["due_time"]), t["minutes"] or 60
        view = load_days(user_id, t["due_date"], 1, now, without=[t["id"]])[0]
        # One moved onto a day that already has one: a day counts once
        double = bool(changed) and t["id"] != changed["id"] and t["habit_id"] == changed["habit_id"]
        if start <= now or not (double or planner.clashes(view, start, minutes, 0)):
            continue
        if changed and t["id"] == changed["id"] and any(o["habit_id"] == t["habit_id"] and o["id"] != t["id"] for o in todos):
            continue  # the user chose this time, so the other one is offered a move
        new = new_time(user_id, t, other_day=double, offered=offered)
        out.append({"session": t["title"], "was": f"{start:%a %H:%M}", "could_move_to": f"{new:%a %H:%M}" if new else None})
        lines.append(f"⚠️ *{t['title']}* {start:%a %H:%M} " + ("would be the second that day" if double else "no longer fits") + (f". Free instead: *{new:%a %H:%M}*" if new else ", and nothing else is free this week"))
        if new:
            offered.append((t["habit_id"], new, minutes))
            buttons.append([{"text": f"Move {t['title'][:30]} {start:%a} to {new:%a %H:%M}",
                             "callback_data": f"p:m:{t['id']}:{new:%Y%m%d%H%M}", "style": "primary"}])
        else:
            buttons.append([{"text": f"Drop {t['title'][:30]} {start:%a}", "callback_data": f"p:d:{t['id']}"}])
    result: Dict[str, Any] = {"clashing_sessions": out} if out else {}

    notes = _overlaps(changed, todos) + _calendar_overlaps(user_id, changed) if changed else []
    if not changed:
        away = {d.day for d in load_days(user_id, days[0], (days[-1] - days[0]).days + 1, now) if d.kind == "away"}
        notes = [f"{t['title']} is still on for {t['due_date']:%a} {t['due_time']:%H:%M}" for t in todos
                 if t["kind"] == "event" and t["due_date"] in away]
    if notes:
        result["also_true"] = notes
        lines += [f"⚠️ {n}" for n in notes]
    if lines:
        keyboard = {"inline_keyboard": buttons + [[{"text": "Leave as is", "callback_data": "p:k:0"}]]} if buttons else None
        result["_ui"] = [{"card": "\n".join(lines), "keyboard": keyboard}]
    return result


def _overlaps(todo: Dict[str, Any], others: List[Dict[str, Any]]) -> List[str]:
    def span(t):
        start = datetime.combine(t["due_date"], t["due_time"])
        return start, start + timedelta(minutes=t["minutes"] or (planner.EVENT_MIN if t["kind"] == "event" else 0))
    a, b = span(todo)
    return [f"{todo['title']} overlaps {t['title']} at {t['due_time']:%H:%M}" for t in others
            if t["id"] != todo["id"] and not t["habit_id"] and span(t)[0] < b and span(t)[1] > a]


def _calendar_overlaps(user_id: int, todo: Dict[str, Any]) -> List[str]:
    if todo["habit_id"]:  # a session gets a new time offered instead
        return []
    start = datetime.combine(todo["due_date"], todo["due_time"])
    end = start + timedelta(minutes=todo["minutes"] or planner.EVENT_MIN)
    return [f"{todo['title']} overlaps {e['title']} in your calendar, {calendar_service.when(e, day_first=False)}"
            for e in calendar_service.find(user_id, start.date(), end.date())
            if e["busy"] and calendar_service.span(e)[0] < end and calendar_service.span(e)[1] > start
            and not _same_name(e["title"], todo["title"])]  # the same appointment, added here for a reminder


def sessions_hit(user_id: int, events: Iterable[calendar_service.Event]) -> Set[date]:
    """The days on which one of these appointments lands on a planned session still ahead."""
    spans = [(e.starts_at, max(e.ends_at, e.starts_at + timedelta(minutes=1))) for e in events]
    now, hit = now_local(), set()
    for t in todo_service.find_todos(user_id, limit=todo_service.EVERYTHING) if spans else []:
        if t["habit_id"] and t["due_date"] and t["due_time"]:
            start = datetime.combine(t["due_date"], t["due_time"])
            end = start + timedelta(minutes=t["minutes"] or 60)
            if start > now and any(a < end and b > start for a, b in spans):
                hit.add(t["due_date"])
    return hit


def refresh_drafts(user_id: int) -> List[Dict[str, Any]]:
    """New cards for offered plans that a changed day has broken."""
    now = now_local()
    return [card for d in _drafts(user_id) if d["sessions"] and not _still_free(user_id, d, now)
            for card in _draft(user_id, dict(d), now).get("_ui", [])]


def _suits(habit: Dict[str, Any], day: date, otherwise: Optional[str] = None) -> bool:
    """Whether the user wants a session on this day, going by its own week. otherwise: the days allowed if nothing says which."""
    week = habit["weeks"].get(monday_of(day), {})
    return (week.get("target") != 0 and day not in week.get("called_off", ())
            and runs_on(week.get("only_days") or habit["only_days"] or otherwise or "daily", day))


def pull_forward(user_id: int, day: date) -> List[Dict[str, Any]]:
    """When a day has become free: a planned session from a busier day that could happen on it instead."""
    now = now_local()
    monday = monday_of(day)
    cards = []
    for goal in habit_service.list_habits(user_id):
        if not goal["target"] or monday != monday_of(now.date()) or not _suits(goal, day):
            continue
        sessions = {t["due_date"]: t for t in _sessions(user_id, goal["id"], monday) if t["due_date"] >= now.date()}
        done = habit_service.done_dates(user_id).get(goal["id"], set())
        days = load_days(user_id, monday, 7, now, without=[t["id"] for t in sessions.values()])
        source = planner.pull_to(days, day, set(sessions), done)
        view = next(d for d in days if d.day == day)
        slot = source and planner.best_slot(view, goal["minutes"], BUFFER, goal["prefer"], now)
        if slot:
            t, new = sessions[source], slot[0]
            cards.append({
                "card": f"🗓 *{t['title']}* on {source:%a} could move to *{new:%a %H:%M}*, now that you're free then.",
                "keyboard": {"inline_keyboard": [[
                    {"text": f"Move it to {new:%a %H:%M}", "callback_data": f"p:m:{t['id']}:{new:%Y%m%d%H%M}", "style": "primary"},
                    {"text": "Leave as is", "callback_data": "p:k:0"}]]}})
    return cards


def new_time(user_id: int, todo: Dict[str, Any], other_day: bool = False, later: bool = False, offered=()) -> Optional[datetime]:
    """
    The best other time for one session, this week. other_day: not the day it is on now. later: a day
    after that, which may be next week. offered: (habit_id, start, minutes) already promised to others.
    """
    now = now_local()
    goal = habit_service.get_habit(user_id, todo["habit_id"])
    if not goal:
        return None
    start, minutes = datetime.combine(todo["due_date"], todo["due_time"]), todo["minutes"] or goal["minutes"]
    done = habit_service.done_dates(user_id).get(goal["id"], set())
    extra = [i for _, s, m in offered for i in _items([s], m)]
    only = habit_service.only_days(goal, monday_of(todo["due_date"]))
    monday = monday_of(max(todo["due_date"], now.date()))
    for week in [monday, monday + timedelta(days=7)] if later else [monday]:
        taken = {t["due_date"] for t in _sessions(user_id, goal["id"], week) if t["id"] != todo["id"]}
        taken |= {d for d in done if monday_of(d) == week} | {s.date() for h, s, _ in offered if h == goal["id"]}
        if monday_of(todo["due_date"]) < monday_of(now.date()) and len(taken) >= (habit_service.target(goal, week) or 7):
            break  # missed last week, and this week has all its sessions
        days = [d for d in load_days(user_id, week, 7, now, without=[todo["id"]], extra=extra)
                if d.day == start.date() or _suits(goal, d.day, only)]
        if later:
            days = [d for d in days if d.day > max(todo["due_date"], now.date())]
        elif other_day:
            days = [d for d in days if d.day != todo["due_date"]]
        session = planner.move(days, start, minutes, now, goal["prefer"], BUFFER, taken)
        if session:
            return session.start
    return None


def move_session(user_id: int, todo_id: int, start: datetime) -> Optional[Dict[str, Any]]:
    """None if that time is no longer free."""
    now = now_local()
    todo = todo_service.get_todo(user_id, todo_id)
    if not todo or todo["status"] not in OPEN or start <= now:
        return None
    if planner.clashes(load_days(user_id, start.date(), 1, now, without=[todo_id])[0], start, todo["minutes"] or 60, 0):
        return None
    return todo_service.update_todo(user_id, todo_id, due_date=start.date(), due_time=start.time())


def push_to_later(user_id: int, todo: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The Tomorrow button. A planned session goes to its best free day, so two never land on one day. None if no day suits it."""
    if todo["habit_id"] and todo["due_time"] and todo["status"] in OPEN:
        start = new_time(user_id, todo, later=True)
        return todo_service.update_todo(user_id, todo["id"], due_date=start.date(), due_time=start.time()) if start else None
    return todo_service.snooze_todo(user_id, todo["id"], days=1)
