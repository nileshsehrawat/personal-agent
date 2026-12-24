from pydantic import BaseModel, Field
from typing import List, Literal, Optional, Union

# Models send IDs as numbers or strings; both must validate
ItemId = Union[int, str]

# Todo Tool Arguments
Priority = Literal["urgent", "high", "medium", "low"]
Window = Literal["today", "overdue", "week", "later", "nodate", "month", "all"]

class AddTodoArgs(BaseModel):
    title: str = Field(..., description="Short, action-first title, e.g. 'Call mom'")
    area: Optional[str] = Field(None, description="Area such as Work, Personal, Projects, Learning. Reuse an existing area when one fits.")
    project: Optional[str] = Field(None, description="Optional project name, e.g. personal-agent. Reuse existing names.")
    priority: Optional[Priority] = Field(None, description="Default medium. urgent only when the user says it is urgent or ASAP.")
    due_date: Optional[str] = Field(None, description="YYYY-MM-DD. 'this week' means this Sunday. Omit when no date was given.")
    due_time: Optional[str] = Field(None, description="HH:MM 24-hour, only when the user gave a time")
    notes: Optional[str] = Field(None, description="Details that don't fit the title: links, error text, repro steps, commands. Copy them exactly.")
    kind: Optional[Literal["task", "event"]] = Field(None, description="task = something to do (default). event = meeting or appointment with others. Gym, study, chores and anything after 'remind me' are tasks.")
    tags: Optional[List[str]] = Field(None, description="Lowercase labels when they clearly apply, e.g. bug, feature, review, deploy, blocked. Reuse existing tags.")
    remind_before: Optional[int] = Field(None, description="Minutes before due_time to remind. Omit for the default: tasks at due_time, events 30 minutes before.")
    nudge: Optional[str] = Field(None, description="Set whenever due_time is set. The line you'll text when it's time: casual, with some personality, specific to this item, under 15 words, no clock times or dates. Not 'Time to X'. E.g. 'Dollar is giving you the eyes. Dinner time.'")

class FindTodosArgs(BaseModel):
    status: Optional[Literal["open", "done", "cancelled", "all"]] = Field("open", description="open = not finished. done = completed log.")
    window: Optional[Window] = Field("all", description=(
        "For open todos: today (overdue + due today + urgent), overdue, week (due by Sunday), later, nodate, all. "
        "For done todos, by completion time: today, week, month, all."))
    area: Optional[str] = Field(None, description="Filter by area")
    project: Optional[str] = Field(None, description="Filter by project")
    priority: Optional[Priority] = Field(None, description="Filter by priority")
    text: Optional[str] = Field(None, description="Words to search in title and notes")
    kind: Optional[Literal["task", "event"]] = Field(None, description="Only tasks or only events")
    tag: Optional[str] = Field(None, description="Filter by one tag, e.g. bug")

class UpdateTodoArgs(BaseModel):
    todo_id: ItemId = Field(..., description="ID of the todo")
    title: Optional[str] = Field(None, description="New title")
    area: Optional[str] = Field(None, description="New area")
    project: Optional[str] = Field(None, description="New project; empty string removes it")
    priority: Optional[Priority] = Field(None, description="New priority")
    status: Optional[Literal["todo", "doing", "cancelled"]] = Field(None, description="doing = started; cancelled = dropped")
    due_date: Optional[str] = Field(None, description="New due date YYYY-MM-DD; empty string removes the date")
    due_time: Optional[str] = Field(None, description="New time HH:MM; empty string removes the time")
    notes: Optional[str] = Field(None, description="Replace the notes")
    append_note: Optional[str] = Field(None, description="Add a line to the notes and keep what is there")
    kind: Optional[Literal["task", "event"]] = Field(None, description="Change between task and event")
    tags: Optional[List[str]] = Field(None, description="Full new list of tags")
    remind_before: Optional[int] = Field(None, description="Minutes before due_time to remind; 0 = at that time")
    nudge: Optional[str] = Field(None, description="New reminder line; rewrite it when the title changes")

class TodoIdArgs(BaseModel):
    todo_id: ItemId = Field(..., description="ID of the todo")

class UndoArgs(BaseModel):
    pass

# Schedule Tool Arguments
class AddScheduleArgs(BaseModel):
    name: str = Field(..., description="Short name, e.g. 'Timesheet reminder'")
    time_of_day: str = Field(..., description="HH:MM 24-hour, user's local time")
    instruction: str = Field(..., description="What to send at that time, written as an instruction to yourself. With todo_title, write the reminder line itself: casual, short, no clock times.")
    todo_title: Optional[str] = Field(None, description="Only for a repeating chore ('feed Dollar every day'): its title. Each run then arrives as a todo with Done buttons. Omit for briefs, reviews and check-ins.")
    days: Optional[str] = Field("daily", description="daily, weekdays, weekends, or a list like mon,wed,fri")
    checklist: Optional[bool] = Field(False, description="True to send today's open todos as a tap-to-complete list. instruction is then the one line above it.")
    todo_buttons: Optional[bool] = Field(False, description="Attach Done/+1h/Tomorrow buttons for today's todos")

class ListSchedulesArgs(BaseModel):
    pass

class UpdateScheduleArgs(BaseModel):
    schedule_id: ItemId = Field(..., description="ID of the schedule")
    name: Optional[str] = Field(None, description="New name")
    time_of_day: Optional[str] = Field(None, description="New time HH:MM")
    days: Optional[str] = Field(None, description="daily, weekdays, weekends, or mon,wed,fri")
    instruction: Optional[str] = Field(None, description="New full instruction for what the message should contain")
    todo_buttons: Optional[bool] = Field(None, description="Attach todo buttons")
    todo_title: Optional[str] = Field(None, description="Title of the todo each run creates; empty string turns that off")
    enabled: Optional[bool] = Field(None, description="false pauses the schedule")

class ScheduleIdArgs(BaseModel):
    schedule_id: ItemId = Field(..., description="ID of the schedule")

# Habits Tool Arguments
class ListHabitsArgs(BaseModel):
    pass

class CreateHabitArgs(BaseModel):
    name: str = Field(..., description="The name of the habit (e.g. 'Read a book')")
    frequency: Optional[str] = Field("daily", description="Frequency of the habit: 'daily', 'weekly', etc.")

class LogHabitArgs(BaseModel):
    habit_id: ItemId = Field(..., description="The unique ID of the habit to log for today")

class GetHabitStreakArgs(BaseModel):
    habit_id: ItemId = Field(..., description="The unique ID of the habit to check streak for")

# Memories Tool Arguments
class AddMemoryArgs(BaseModel):
    content: str = Field(..., description="One short fact in third person, e.g. 'Has a golden retriever named Dollar.' No todos, reminders or schedules.")
    importance: Optional[int] = Field(1, description="Importance level from 1 to 5 (default: 1)")

class ListMemoriesArgs(BaseModel):
    pass

class DeleteMemoryArgs(BaseModel):
    memory_id: ItemId = Field(..., description="The unique ID of the memory to delete")
