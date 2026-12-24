from typing import Optional
from app.agent.registry import registry
from app.agent.schemas import (
    AddTodoArgs, FindTodosArgs, UpdateTodoArgs, TodoIdArgs, UndoArgs,
    AddScheduleArgs, ListSchedulesArgs, UpdateScheduleArgs, ScheduleIdArgs,
    CreateHabitArgs, ListHabitsArgs, LogHabitArgs, GetHabitStreakArgs,
    AddMemoryArgs, ListMemoriesArgs, DeleteMemoryArgs
)
from app.services import (
    todo_service,
    schedule_service,
    habit_service,
    memory_service
)

# --- TODO TOOLS ---

def _id(value) -> Optional[int]:
    try:
        return int(str(value).lstrip("#"))
    except ValueError:
        return None


@registry.register_tool(
    name="add_todo",
    description="Add one task or event. Also the tool for every one-off reminder ('remind me at 1 PM', 'in 10 minutes').",
    args_schema=AddTodoArgs,
)
def add_todo_tool(user_id: int, **args):
    if todo_service.is_past(args.get("due_date"), args.get("due_time")):
        return {"success": False, "message": "Not saved: that time has already passed. If the user asked for this in "
                                             "their latest message, use the next time it comes up. Otherwise skip it."}
    todo = todo_service.add_todo(user_id, **args)
    return {"success": True, "todo": todo_service.to_public(todo)}


@registry.register_tool(
    name="find_todos",
    description=(
        "Search todos. Use for 'what's pending', 'what's on my plate', 'anything for work this week', "
        "and for the done log ('what did I finish this week')."
    ),
    args_schema=FindTodosArgs,
)
def find_todos_tool(user_id: int, status: str = "open", window: str = "all", **filters):
    rows = todo_service.find_todos(user_id, status=status or "open", window=window or "all", **filters)
    # Grouped here so replies list each area once, most pressing first within it
    by_area = {}
    for r in rows:
        t = todo_service.to_public(r)
        by_area.setdefault(t.pop("area"), []).append(
            {k: v for k, v in t.items() if v is not None and k not in ("due_date", "due_time", "kind") or v == "event"}
        )
    return {"count": len(rows), "by_area": by_area}


@registry.register_tool(
    name="update_todo",
    description="Change a todo: reschedule, reprioritise, rename, move area/project, mark as doing, or cancel.",
    args_schema=UpdateTodoArgs,
)
def update_todo_tool(user_id: int, todo_id, **changes):
    tid = _id(todo_id)
    todo = todo_service.update_todo(user_id, tid, **changes) if tid else None
    if not todo:
        return {"success": False, "message": f"Todo {todo_id} not found."}
    return {"success": True, "todo": todo_service.to_public(todo)}


@registry.register_tool(
    name="complete_todo",
    description="Mark a todo as done. It moves to the done log.",
    args_schema=TodoIdArgs,
)
def complete_todo_tool(user_id: int, todo_id):
    tid = _id(todo_id)
    todo = todo_service.complete_todo(user_id, tid) if tid else None
    if not todo:
        return {"success": False, "message": f"Todo {todo_id} not found."}
    return {"success": True, "todo": todo_service.to_public(todo)}


@registry.register_tool(
    name="delete_todo",
    description="Permanently delete a todo added by mistake. To drop a real todo, use update_todo with status cancelled.",
    args_schema=TodoIdArgs,
)
def delete_todo_tool(user_id: int, todo_id):
    tid = _id(todo_id)
    if tid and todo_service.delete_todo(user_id, tid):
        return {"success": True, "message": f"Todo {todo_id} deleted."}
    return {"success": False, "message": f"Todo {todo_id} not found."}


@registry.register_tool(
    name="undo_last_change",
    description="Undo the user's last todo change (add, edit, complete, cancel or delete) from the last 10 minutes.",
    args_schema=UndoArgs,
)
def undo_tool(user_id: int):
    result = todo_service.undo_last(user_id)
    if not result:
        return {"success": False, "message": "Nothing to undo from the last 10 minutes."}
    return {"success": True, "message": result}


# --- SCHEDULE TOOLS ---

@registry.register_tool(
    name="add_schedule",
    description="Create a REPEATING message. Only when the user says it repeats (every day, weekdays, each Monday). Never for a one-off reminder.",
    args_schema=AddScheduleArgs,
)
def add_schedule_tool(user_id: int, **args):
    try:
        row = schedule_service.add_schedule(user_id, **{k: v for k, v in args.items() if v is not None})
    except ValueError as e:
        return {"success": False, "message": str(e)}
    return {"success": True, "schedule": schedule_service.to_public(row)}


@registry.register_tool(
    name="list_schedules",
    description="List scheduled messages, including the morning brief and weekly review.",
    args_schema=ListSchedulesArgs,
)
def list_schedules_tool(user_id: int):
    return [schedule_service.to_public(s) for s in schedule_service.list_schedules(user_id)]


@registry.register_tool(
    name="update_schedule",
    description="Change a scheduled message: time, days, what it contains (instruction), buttons, or pause/resume.",
    args_schema=UpdateScheduleArgs,
)
def update_schedule_tool(user_id: int, schedule_id, **changes):
    sid = _id(schedule_id)
    try:
        row = schedule_service.update_schedule(user_id, sid, **changes) if sid else None
    except ValueError as e:
        return {"success": False, "message": str(e)}
    if not row:
        return {"success": False, "message": f"Schedule {schedule_id} not found."}
    return {"success": True, "schedule": schedule_service.to_public(row)}


@registry.register_tool(
    name="delete_schedule",
    description="Delete a scheduled message.",
    args_schema=ScheduleIdArgs,
)
def delete_schedule_tool(user_id: int, schedule_id):
    sid = _id(schedule_id)
    if sid and schedule_service.delete_schedule(user_id, sid):
        return {"success": True, "message": f"Schedule {schedule_id} deleted."}
    return {"success": False, "message": f"Schedule {schedule_id} not found."}


# --- HABIT TOOLS ---

@registry.register_tool(
    name="create_habit",
    description="Create a new habit to track, such as drinking water or exercising daily.",
    args_schema=CreateHabitArgs,
    requires_user_id=True
)
def create_habit_tool(user_id: int, name: str, frequency: str = "daily"):
    habit_id = habit_service.create_habit(user_id, name, frequency)
    return {"success": True, "habit_id": habit_id, "message": f"Habit '{name}' created successfully."}


@registry.register_tool(
    name="list_habits",
    description="List all habits tracked by the user and their current streaks.",
    args_schema=ListHabitsArgs,
    requires_user_id=True
)
def list_habits_tool(user_id: int):
    habits = habit_service.list_habits(user_id)
    # database tuple: (id, user_id, name, frequency, created_at)
    formatted = []
    for h in habits:
        streak = habit_service.get_streak(h[0])
        formatted.append({
            "id": h[0],
            "user_id": h[1],
            "name": h[2],
            "frequency": h[3],
            "streak": streak,
            "created_at": str(h[4]) if h[4] is not None else None
        })
    return formatted


@registry.register_tool(
    name="log_habit",
    description="Log/mark a habit as completed/done for today.",
    args_schema=LogHabitArgs,
    requires_user_id=True
)
def log_habit_tool(user_id: int, habit_id):
    try:
        id_val = int(habit_id)
    except ValueError:
        return {"success": False, "message": f"Invalid habit ID format: '{habit_id}'. Must be a number."}
    success = habit_service.log_habit(user_id, id_val)
    if success:
        return {"success": True, "message": f"Habit {habit_id} logged successfully for today."}
    return {"success": False, "message": f"Could not log habit {habit_id}. It may already be logged for today or does not exist."}


@registry.register_tool(
    name="get_habit_streak",
    description="Get the current daily/weekly streak count for a habit.",
    args_schema=GetHabitStreakArgs,
    requires_user_id=True
)
def get_habit_streak_tool(user_id: int, habit_id):
    try:
        id_val = int(habit_id)
    except ValueError:
        return {"success": False, "message": f"Invalid habit ID format: '{habit_id}'. Must be a number."}
    if not any(h[0] == id_val for h in habit_service.list_habits(user_id)):
        return {"success": False, "message": f"Habit {habit_id} not found."}
    streak = habit_service.get_streak(id_val)
    return {"habit_id": habit_id, "streak": streak}


# --- MEMORY TOOLS ---

@registry.register_tool(
    name="add_memory",
    description="Save one new lasting fact the user just told you. Never for facts already listed under MEMORIES.",
    args_schema=AddMemoryArgs,
    requires_user_id=True
)
def add_memory_tool(user_id: int, content: str, importance: int = 1):
    memory_id = memory_service.add_memory(user_id, content, importance)
    return {"success": True, "memory_id": memory_id, "message": "Information saved to long-term memory."}


@registry.register_tool(
    name="list_memories",
    description="List all stored memories and facts about the user.",
    args_schema=ListMemoriesArgs,
    requires_user_id=True
)
def list_memories_tool(user_id: int):
    memories = memory_service.list_memories(user_id)
    # database tuple: (id, user_id, content, importance, created_at)
    formatted = []
    for m in memories:
        formatted.append({
            "id": m[0],
            "user_id": m[1],
            "content": m[2],
            "importance": m[3],
            "created_at": str(m[4]) if m[4] is not None else None
        })
    return formatted


@registry.register_tool(
    name="delete_memory",
    description="Delete a stored memory or fact by its ID.",
    args_schema=DeleteMemoryArgs,
    requires_user_id=True
)
def delete_memory_tool(user_id: int, memory_id):
    try:
        id_val = int(memory_id)
    except ValueError:
        return {"success": False, "message": f"Invalid memory ID format: '{memory_id}'. Must be a number."}
    success = memory_service.delete_memory(user_id, id_val)
    if success:
        return {"success": True, "message": f"Memory {memory_id} deleted."}
    return {"success": False, "message": f"Memory {memory_id} not found."}
