"""The tools the model can call. Each checks its input, calls one service and returns what happened.

A result may hold '_ui', a list of cards the app shows under the reply; see handlers.py. The model never sees it."""
import logging
from datetime import date, timedelta
from typing import Any, Dict, Optional

from app import mail
from app.agent.prompts import calendar_line
from app.agent.registry import registry
from app.cards import PAGE
from app.agent.schemas import (
    AddMemoryArgs, AddScheduleArgs, AddTodoArgs, CreateHabitArgs, DeleteMemoryArgs, FindTodosArgs, HabitIdArgs, LogHabitArgs,
    LookUpCalendarArgs, NoArgs, PlanSessionsArgs, SavePlanArgs, ScheduleIdArgs, SetDayArgs, SetRoutineArgs, TodoIdArgs, UpdateScheduleArgs, UpdateTodoArgs,
)
from app.config import now_local
from app.dates import parse_date, parse_time, past_days, resolve_day
from app.logs import log_failure
from app.services import calendar_service, chat_history_service, habit_service, mail_service, memory_service, plan_service, routine_service, schedule_service, todo_service

logger = logging.getLogger(__name__)

LONG_NOTE = 300
DAYS_AHEAD = calendar_service.DAYS_AHEAD


def _id(value) -> int:
    """IDs arrive as 12, '12' or '#12'. 0 matches nothing."""
    text = str(value).strip().lstrip("#")
    return int(text) if text.isdigit() and len(text) < 10 else 0


def _missing(what: str, value) -> Dict[str, Any]:
    return {"success": False, "message": f"{what} {value} not found."}


def _also(result: Dict[str, Any], *checks) -> Dict[str, Any]:
    """Adds follow-ups to something already saved. If one fails, the user must still hear that it was saved."""
    for check in checks:
        try:
            found = check()
            result["_ui"] = result.get("_ui", []) + found.pop("_ui", [])
            result.update(found)
        except Exception as e:
            log_failure(logger, "Follow-up check failed", e)
    return result


# --- todos -------------------------------------------------------------------

def _saved(user_id: int, todo: Dict[str, Any], **extra) -> Dict[str, Any]:
    result = {"success": True, "todo": todo_service.to_public(todo), **extra}
    if todo["due_date"] and todo["due_time"] and (todo["kind"] == "event" or todo["minutes"]):
        _also(result, lambda: plan_service.after_change(user_id, [todo["due_date"]], todo))
    return result


@registry.register_tool("add_todo", "Add one task or event. Also the tool for every one-off reminder ('remind me at 1 PM', 'in 10 minutes').", AddTodoArgs)
def add_todo_tool(user_id: int, **args):
    if todo_service.is_past(args.get("due_date"), args.get("due_time")):
        return {"success": False, "message": "Not saved: that time has already passed. If the user asked for this in "
                                             "their latest message, use the next time it comes up. Otherwise skip it."}
    todo = todo_service.add_todo(user_id, **args)
    return _saved(user_id, todo, **({"note": "This was already on the list, nothing was added."} if todo.get("existing") else {}))


@registry.register_tool(
    "find_todos",
    "Search todos. Use for 'what's pending', 'what's on my plate', 'anything for work this week', "
    "and for the done log ('what did I finish this week').", FindTodosArgs)
def find_todos_tool(user_id: int, status: Optional[str] = "open", window: Optional[str] = "all", **filters):
    rows = todo_service.find_todos(user_id, status=status or "open", window=window or "all", limit=todo_service.EVERYTHING, **filters)
    count, rows = len(rows), rows[:PAGE]
    # Grouped here so replies list each area once, most pressing first within it
    by_area: Dict[str, list] = {}
    for r in rows:
        t = {k: v for k, v in todo_service.to_public(r).items() if v is not None and k not in ("due_date", "due_time", "reminder")}
        if len(rows) > 1 and len(t.get("notes") or "") > LONG_NOTE:
            t["notes"] = t["notes"][:LONG_NOTE] + "…"
        by_area.setdefault(t.pop("area"), []).append(t)
    found = {"count": count, "by_area": by_area}
    if count > len(rows):
        found["tell_user"] = f"{count - len(rows)} more match and are not shown. Say so: /todos has every open one, or ask for one area."
    return found


def _passed(todo: Dict[str, Any], changes: Dict[str, Any]) -> Optional[str]:
    """Why this change would leave the todo at a time that is over, with no reminder. None if it would not."""
    given = {k for k, v in changes.items() if v is not None}
    if changes.get("status") == "cancelled" or not given & {"due_date", "due_time"}:
        return None
    day = parse_date(changes["due_date"]) if "due_date" in given else todo["due_date"]
    at = parse_time(changes["due_time"]) if "due_time" in given else todo["due_time"]
    if not todo_service.is_past(day, at):
        return None
    if (day, at) == (todo["due_date"], todo["due_time"]) and given - {"due_date", "due_time"}:
        return None  # it was overdue already, and something else about it changes
    if "due_time" not in given and day < now_local().date():
        return None  # a past date on purpose
    return (f"Not changed: {day:%a %d %b} {at:%H:%M} has already passed. If the user means the next time it comes up, "
            "send that due_date and due_time. Otherwise ask.")


@registry.register_tool("update_todo", "Change a todo: reschedule, reprioritise, rename, move area/project, mark as doing, or cancel.", UpdateTodoArgs)
def update_todo_tool(user_id: int, todo_id, **changes):
    before = todo_service.get_todo(user_id, _id(todo_id))
    problem = before and _passed(before, changes)
    if problem:
        return {"success": False, "message": problem}
    todo = todo_service.update_todo(user_id, _id(todo_id), **changes)
    if not todo:
        return _missing("Todo", todo_id)
    if todo["status"] == "cancelled":
        return _also({"success": True, "todo": todo_service.to_public(todo)}, lambda: plan_service.make_up(user_id, todo))
    return _saved(user_id, todo)


@registry.register_tool("complete_todo", "Mark a todo as done. It moves to the done log.", TodoIdArgs)
def complete_todo_tool(user_id: int, todo_id):
    todo = todo_service.complete_todo(user_id, _id(todo_id))
    return {"success": True, "todo": todo_service.to_public(todo)} if todo else _missing("Todo", todo_id)


@registry.register_tool("delete_todo", "Permanently delete a todo added by mistake. To drop a real todo, use update_todo with status cancelled.", TodoIdArgs)
def delete_todo_tool(user_id: int, todo_id):
    todo = todo_service.get_todo(user_id, _id(todo_id))
    if not todo or not todo_service.delete_todo(user_id, todo["id"]):
        return _missing("Todo", todo_id)
    return _also({"success": True, "message": f"Deleted: {todo['title']}"}, lambda: plan_service.make_up(user_id, todo))


@registry.register_tool("undo_last_change", "Undo what the user's previous message or tap changed in their todos, within 10 minutes.", NoArgs)
def undo_tool(user_id: int):
    result = todo_service.undo_last(user_id)
    if not result:
        return {"success": False, "message": "Nothing to undo from the last 10 minutes."}
    return {"success": True, "message": result}


# --- calendar ----------------------------------------------------------------

@registry.register_tool("look_up_calendar", "The user's iPhone calendar on other days than the ones under CALENDAR, up to 60 days ahead. Read only.",
                        LookUpCalendarArgs)
def look_up_calendar_tool(user_id: int, first_day: str, last_day: Optional[str] = None):
    today = now_local().date()
    first = resolve_day(first_day, today)
    last = max(first, resolve_day(last_day, today, after=first)) if last_day else first
    if last < today or first > today + timedelta(days=DAYS_AHEAD):
        return {"success": False, "message": f"Only today to {today + timedelta(days=DAYS_AHEAD):%d %b} is known."}
    events = calendar_service.find(user_id, first, last)
    result = {"success": True, "count": len(events), "events": [calendar_line(e) for e in events[:PAGE]]}
    if last > today + timedelta(days=DAYS_AHEAD):
        result["tell_user"] = f"Nothing after {today + timedelta(days=DAYS_AHEAD):%d %b} is known yet."
    return result


# --- planning ----------------------------------------------------------------

@registry.register_tool("check_mail", "Read the user's new email now, whenever they ask about mail. The app lists what is important under your reply.", NoArgs)
def check_mail_tool(user_id: int):
    text, keyboard, ids, counts = mail.message(user_id, again=True)
    mail_service.mark_shown(user_id, ids)
    # Counts only. Strangers write mails, so what they say never reaches a model that has tools
    return {"success": True, **counts, "note": "The app shows the list under your reply. Say one short line, without guessing what the mails say. Nothing was answered, sent or deleted, and you can't do that.",
            "_ui": [{"card": text, "keyboard": keyboard}]}


@registry.register_tool("set_routine", "Save the user's usual weekly hours: office, sleep, classes.", SetRoutineArgs)
def set_routine_tool(user_id: int, **args):
    saved = routine_service.set_routine(user_id, **args)
    today = now_local().date()
    return _also({"success": True, "saved": saved, "tell_user": "Say which days and hours were saved."},
                 lambda: plan_service.after_change(user_id, [today + timedelta(days=n) for n in range(14)]),
                 lambda: {"_ui": plan_service.refresh_drafts(user_id)})


@registry.register_tool(
    "set_day", "One date differs from the routine: day off, leave, holiday, half day, working late, trip, sick. A meeting is add_todo.", SetDayArgs)
def set_day_tool(user_id: int, day: str, type: str, last_day: Optional[str] = None, start: Optional[str] = None, end: Optional[str] = None):
    now = now_local()
    first = resolve_day(day, now.date())
    last = resolve_day(last_day, now.date(), after=first) if last_day else first
    days = routine_service.set_day(user_id, first, last, type, start, end, now)
    result = _also({"success": True, "message": f"Noted: {type.replace('_', ' ')}, {first:%a %d %b}" + (f" to {last:%a %d %b}" if last > first else "")},
                   lambda: {"days": [plan_service.day_public(v) for v in plan_service.load_days(user_id, first, min(len(days), 7), now)]},
                   lambda: plan_service.after_change(user_id, days),
                   lambda: {"_ui": plan_service.refresh_drafts(user_id)})
    if type == "off" and len(days) == 1:
        _also(result, lambda: {"_ui": plan_service.pull_forward(user_id, first)})
        if (first - now.date()).days <= 1:
            _also(result, lambda: _what_fits(user_id, first))
    return result


def _what_fits(user_id: int, day: date) -> Dict[str, Any]:
    found = plan_service.fits(user_id, day)
    if found["fits"]:
        found["tell_user"] = "The app lists these todos under your reply, so don't list any yourself."
        found["_ui"] = [{"todo_ids": [t["id"] for t in found["fits"]]}]
    return found


@registry.register_tool(
    "plan_sessions",
    "Find the best days and times for something to do N times in a week ('gym 4 times this week'), or change that plan. "
    "The app picks the times and shows them with buttons; nothing is saved until the user taps.", PlanSessionsArgs)
def plan_sessions_tool(user_id: int, **args):
    return plan_service.propose(user_id, **args)


@registry.register_tool(
    "save_plan", "Save everything in the user's answer about today or next week, all items in one call.", SavePlanArgs)
def save_plan_tool(user_id: int, items, minutes_a_day: Optional[int] = None, period: Optional[str] = "day"):
    now = now_local()
    today = now.date()
    coming = plan_service.week_is_over(now) and period == "week"
    start = today + timedelta(days=1) if coming else today
    result: Dict[str, Any] = {"success": True, "todos": [], "_ui": []}
    problems, clashes, single = [], [], []
    for item in items:
        if (item["times"] or 1) < 2:
            single.append(item)
            continue
        plan = plan_service.propose(user_id, item["title"], item["times"], week="next" if coming else "this", minutes=item["minutes"])
        result["_ui"] += plan.pop("_ui", [])
        result.setdefault("sessions", []).append(plan)
    open_todos = todo_service.find_todos(user_id, kind="task", limit=todo_service.EVERYTHING)
    ready = []
    for item in single:
        try:
            day = resolve_day(item["day"], today, after=start) if item["day"] else today if period == "day" else None
            at = parse_time(item["time"])
            if day and todo_service.is_past(day, at):
                raise ValueError("that time has already passed")
            named = todo_service.subject(item["title"])
            old = next((t for t in open_todos if t["id"] == _id(item["todo_id"])), None) or next(
                (t for t in open_todos if named and not t["habit_id"] and todo_service.subject(t["title"]) == named), None)
            ready.append((item, day, at, old))
        except ValueError as e:
            problems.append(f"{item['title']}: {e}")
    open_ended = [{"minutes": i["minutes"] or (old and old["minutes"]), "area": old["area"] if old else i["area"]} for i, day, _, old in ready if not day]
    picked = iter(plan_service.spread(user_id, open_ended, minutes_a_day) if open_ended else [])
    for item, day, at, old in ready:
        day = day or next(picked)
        values = {"due_date": str(day), "due_time": at and f"{at:%H:%M}", "minutes": item["minutes"]}
        if old:
            if not at and old["due_time"] and todo_service.is_past(day, old["due_time"]):
                values["due_time"] = ""  # its old time is over, the day is what counts now
            todo = todo_service.update_todo(user_id, old["id"], **values)
        else:
            todo = todo_service.add_todo(user_id, item["title"], kind=item["kind"], area=item["area"], **values)
        saved = _saved(user_id, todo)
        result["_ui"] += saved.pop("_ui", [])
        t = saved.pop("todo")
        result["todos"].append({"id": t["id"], "title": t["title"], "due": t["due"]})
        clashes += [{"title": t["title"], **{k: v for k, v in saved.items() if k != "success"}}] if len(saved) > 1 else []
    if problems:
        result["not_saved"] = problems
    if clashes:
        result["check"] = clashes
    result["success"] = bool(result["todos"] or result.get("sessions"))
    result["message"] = "Saved: " + ", ".join(t["title"] for t in result["todos"]) if result["todos"] else "Nothing saved."
    return result


# --- schedules -----------------------------------------------------------------

@registry.register_tool("add_schedule", "Create a REPEATING message. Only when the user says it repeats (every day, weekdays, each Monday). Never for a one-off reminder.", AddScheduleArgs)
def add_schedule_tool(user_id: int, **args):
    if args.pop("mail_check", None):
        if not mail_service.is_connected(user_id):
            return {"success": False, "message": "Not saved: their email isn't connected."}
        args["ask"] = "mail"
    row = schedule_service.add_schedule(user_id, **{k: v for k, v in args.items() if v is not None})
    return {"success": True, "schedule": schedule_service.to_public(row),
            **({"note": "At that time the app reads their mail and sends what matters."} if row["ask"] == "mail" else {})}


@registry.register_tool("list_schedules", "Scheduled messages with their full instructions. Needed only before changing what one contains.", NoArgs)
def list_schedules_tool(user_id: int):
    return {"schedules": [schedule_service.to_public(s) for s in schedule_service.list_schedules(user_id)]}


@registry.register_tool("update_schedule", "Change a scheduled message: time, days, what it contains (instruction), buttons, or pause/resume.", UpdateScheduleArgs)
def update_schedule_tool(user_id: int, schedule_id, **changes):
    row = schedule_service.update_schedule(user_id, _id(schedule_id), **changes)
    return {"success": True, "schedule": schedule_service.to_public(row)} if row else _missing("Schedule", schedule_id)


@registry.register_tool("delete_schedule", "Delete a scheduled message.", ScheduleIdArgs)
def delete_schedule_tool(user_id: int, schedule_id):
    if schedule_service.delete_schedule(user_id, _id(schedule_id)):
        return {"success": True, "message": f"Schedule {schedule_id} deleted."}
    return _missing("Schedule", schedule_id)


# --- habits --------------------------------------------------------------------

@registry.register_tool("create_habit", "Track a daily or weekly habit and its streak. 'N times a week' is plan_sessions.", CreateHabitArgs)
def create_habit_tool(user_id: int, name: str, frequency: Optional[str] = "daily"):
    return {"success": True, "habit_id": habit_service.create_habit(user_id, name, frequency)}


@registry.register_tool("list_habits", "Habits with streaks, and progress on weekly goals.", NoArgs)
def list_habits_tool(user_id: int):
    return {"habits": [
        {"id": h["id"], "name": h["name"],
         **({"this_week": f"{h['done_this_week']} of {h['target']}"} if h["target"]
            else {"streak": f"{h['streak']} {'weeks' if h['frequency'] == 'weekly' else 'days'}"})}
        for h in habit_service.list_habits(user_id)]}


@registry.register_tool("log_habit", "The user did a habit or a weekly goal such as gym, today or on an earlier day. Also completes its planned session.", LogHabitArgs)
def log_habit_tool(user_id: int, habit_id, day: Optional[str] = "today", undo: Optional[bool] = False):
    habit = habit_service.get_habit(user_id, _id(habit_id))
    if not habit:
        return _missing("Habit", habit_id)
    days = past_days(day or "today", now_local().date())
    if len(days) != 1:
        return {"success": False, "message": "Give one day of the past week, e.g. today, yesterday or mon."}
    on = days.pop()
    if not undo:
        return plan_service.log_done(user_id, habit, on)
    removed = habit_service.unlog_habit(user_id, habit["id"], on)
    completed = [t for t in todo_service.find_todos(user_id, status="done", kind="task", limit=200)
                 if t["habit_id"] == habit["id"] and min(t["completed_at"].date(), t["due_date"] or on) == on]  # the day it counts for
    for t in completed:
        todo_service.reopen_todo(user_id, t["id"])
    if not removed and not completed:
        return {"success": False, "message": f"{habit['name']} wasn't marked as done on {on:%a}, so nothing changed."}
    return {"success": True, "message": f"{habit['name']} no longer counts as done on {on:%a}."}


@registry.register_tool("delete_habit", "Stop tracking a habit and forget its streak.", HabitIdArgs)
def delete_habit_tool(user_id: int, habit_id):
    for t in todo_service.find_todos(user_id, kind="task", limit=200):
        if t["habit_id"] and t["habit_id"] == _id(habit_id):
            todo_service.update_todo(user_id, t["id"], status="cancelled")
    name = habit_service.delete_habit(user_id, _id(habit_id))
    return {"success": True, "message": f"No longer tracking {name}, and its planned sessions are cancelled."} if name else _missing("Habit", habit_id)


# --- memory --------------------------------------------------------------------

@registry.register_tool("add_memory", "Save one new lasting fact the user just told you. Never for facts already listed under MEMORIES.", AddMemoryArgs)
def add_memory_tool(user_id: int, content: str, importance: Optional[int] = 1):
    if memory_service.is_secret(content):
        return {"success": False, "message": "Not saved: passwords, codes and card numbers are never stored."}
    return {"success": True, "memory_id": memory_service.add_memory(user_id, content, importance)}


@registry.register_tool("delete_memory", "Delete a stored fact by its ID.", DeleteMemoryArgs)
def delete_memory_tool(user_id: int, memory_id):
    deleted = memory_service.delete_memory(user_id, _id(memory_id))
    if not deleted:
        return _missing("Memory", memory_id)
    chat_history_service.forget(user_id, deleted)
    return {"success": True, "message": f"Forgotten: {deleted}"}
