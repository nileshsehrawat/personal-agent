"""Arguments of each tool. Descriptions are sent to the model on every call, so they are kept short."""
from typing import List, Literal, Optional, Union

from pydantic import BaseModel, Field

# Models send IDs as numbers or strings; both must validate
ItemId = Union[int, str]
Priority = Literal["urgent", "high", "medium", "low"]
Window = Literal["today", "overdue", "week", "later", "nodate", "month", "all"]


class NoArgs(BaseModel):
    pass


class AddTodoArgs(BaseModel):
    title: str = Field(..., description="Short, action-first title, e.g. 'Call mom'")
    area: Optional[str] = Field(None, description="e.g. Work, Personal, Projects, Learning. Reuse an existing one when it fits.")
    project: Optional[str] = Field(None, description="e.g. personal-agent. Reuse existing names.")
    priority: Optional[Priority] = Field(None, description="Default medium. urgent only when the user says urgent or ASAP.")
    due_date: Optional[str] = Field(None, description="YYYY-MM-DD. Omit when no date was given.")
    due_time: Optional[str] = Field(None, description="HH:MM 24-hour, only when the user gave a time")
    minutes: Optional[int] = Field(None, ge=1, le=1440, description="How long it takes, only when the user said, e.g. a meeting 5:30 to 7 is 90")
    notes: Optional[str] = Field(None, description="Details that don't fit the title, copied exactly. Never the day or time: they have their own fields and change")
    kind: Optional[Literal["task", "event"]] = Field(None, description="Default task")
    tags: Optional[List[str]] = Field(None, description="Lowercase labels, reuse existing ones")
    remind_before: Optional[int] = Field(None, description="Minutes before due_time to remind. Omit for the default: tasks at due_time, events 30 minutes before.")
    nudge: Optional[str] = Field(None, description="Set whenever due_time is set: the line you'll text then. Casual, specific to this item, under 15 words, no times or dates, not 'Time to X'. E.g. 'Bruno is giving you the eyes. Dinner time.'")


class FindTodosArgs(BaseModel):
    status: Optional[Literal["open", "done", "cancelled", "all"]] = Field("open", description="open = not finished. done = completed log.")
    window: Optional[Window] = Field("all", description=(
        "For open todos: today (overdue + due today + urgent), overdue, week (due by Sunday), month, later, nodate, all. "
        "For done: today, week, month, all."))
    area: Optional[str] = None
    project: Optional[str] = None
    priority: Optional[Priority] = None
    text: Optional[str] = Field(None, description="Words to search in title and notes")
    kind: Optional[Literal["task", "event"]] = None
    tag: Optional[str] = None


class LookUpCalendarArgs(BaseModel):
    first_day: str = Field(..., description="today, tomorrow, a weekday, '20 jan' or YYYY-MM-DD")
    last_day: Optional[str] = Field(None, description="Omit for one day")


class UpdateTodoArgs(BaseModel):
    todo_id: ItemId
    title: Optional[str] = None
    area: Optional[str] = None
    project: Optional[str] = Field(None, description="Empty string removes it")
    priority: Optional[Priority] = None
    status: Optional[Literal["todo", "doing", "cancelled"]] = Field(None, description="doing = started; cancelled = dropped")
    due_date: Optional[str] = Field(None, description="YYYY-MM-DD; empty string removes the date")
    due_time: Optional[str] = Field(None, description="HH:MM; empty string removes the time")
    minutes: Optional[int] = Field(None, ge=1, le=1440, description="How long it takes")
    notes: Optional[str] = Field(None, description="Replace the notes")
    append_note: Optional[str] = Field(None, description="Add a line to the notes and keep what is there")
    kind: Optional[Literal["task", "event"]] = None
    tags: Optional[List[str]] = Field(None, description="Full new list of tags")
    remind_before: Optional[int] = Field(None, description="Minutes before due_time to remind; 0 = at that time")
    nudge: Optional[str] = Field(None, description="New reminder line; rewrite it when the title changes")


class TodoIdArgs(BaseModel):
    todo_id: ItemId


class AddScheduleArgs(BaseModel):
    name: str = Field(..., description="Short name, e.g. 'Timesheet reminder'")
    time_of_day: str = Field(..., description="HH:MM 24-hour, user's local time")
    instruction: str = Field(..., description="What to send, as an instruction to yourself. With todo_title, the reminder line itself: casual, short, no clock times.")
    todo_title: Optional[str] = Field(None, description="Only for a repeating chore: its title, so each run arrives as a todo with Done buttons. Omit for briefs and check-ins.")
    days: Optional[str] = Field("daily", description="daily, weekdays, weekends, or a list like mon,wed,fri")
    mail_check: Optional[bool] = Field(False, description="True only for checking the user's email at that time. The app does it, nothing else is sent.")
    checklist: Optional[bool] = Field(False, description="True to send today's open todos as a tap-to-complete list. instruction is then the one line above it.")
    todo_buttons: Optional[bool] = Field(False, description="Attach buttons for today's todos")


class UpdateScheduleArgs(BaseModel):
    schedule_id: ItemId
    name: Optional[str] = None
    time_of_day: Optional[str] = Field(None, description="HH:MM")
    days: Optional[str] = Field(None, description="daily, weekdays, weekends, or mon,wed,fri")
    instruction: Optional[str] = Field(None, description="New full instruction for what the message should contain")
    todo_buttons: Optional[bool] = None
    todo_title: Optional[str] = Field(None, description="Title of the todo each run creates; empty string turns that off")
    enabled: Optional[bool] = Field(None, description="false pauses the schedule")


class ScheduleIdArgs(BaseModel):
    schedule_id: ItemId


class CreateHabitArgs(BaseModel):
    name: str = Field(..., description="e.g. 'Read a book'")
    frequency: Optional[Literal["daily", "weekly"]] = "daily"


class HabitIdArgs(BaseModel):
    habit_id: ItemId


class LogHabitArgs(BaseModel):
    habit_id: ItemId
    day: Optional[str] = Field("today", description="today, yesterday, or a weekday of the past week, e.g. mon")
    undo: Optional[bool] = Field(False, description="True if they did not do it after all")


class SetRoutineArgs(BaseModel):
    name: str = Field(..., description="e.g. Office, Sleep, Class")
    kind: Literal["work", "sleep", "other"]
    days: str = Field(..., description="weekdays, weekends, daily or mon,wed. none removes it.")
    start: Optional[str] = Field(None, description="HH:MM 24-hour")
    end: Optional[str] = Field(None, description="HH:MM 24-hour")


class SetDayArgs(BaseModel):
    day: str = Field(..., description="The user's word: today, tomorrow, fri, next mon. Else YYYY-MM-DD.")
    type: Literal["off", "half_day", "hours", "away", "normal"] = Field(..., description="off = no work. hours = different work hours that day. away = trip or sick, plan nothing. normal = clear it.")
    last_day: Optional[str] = Field(None, description="For several days in a row, same format")
    start: Optional[str] = Field(None, description="For hours: HH:MM")
    end: Optional[str] = Field(None, description="For hours: HH:MM")


class PlanSessionsArgs(BaseModel):
    name: str = Field(..., description="Short, e.g. Gym")
    times: int = Field(..., description="Total for the week, counting any already done. 0 skips that week, or ends the goal if repeats.")
    week: Optional[Literal["this", "next"]] = Field(None, description="Only if the user names a week")
    repeats: Optional[bool] = Field(None, description="True for every week")
    minutes: Optional[int] = Field(None, description="Length, if the user said")
    prefer: Optional[Literal["morning", "afternoon", "evening", "any"]] = Field(None, description="Only if the user said")
    only_days: Optional[str] = Field(None, description="Days the user named, e.g. tue,thu. daily lifts an earlier limit.")
    done_days: Optional[str] = Field(None, description="Days already done this week, e.g. mon or today")


class PlanItem(BaseModel):
    title: str = Field(..., description="Short, action-first. Technical text exactly as written")
    todo_id: Optional[ItemId] = Field(None, description="Its ID if it is already in OPEN TODOS")
    day: Optional[str] = Field(None, description="Only if the user named one: today, wed or YYYY-MM-DD. Omit it otherwise, the app picks a day.")
    time: Optional[str] = Field(None, description="HH:MM 24-hour, only if the user named a clock time")
    minutes: Optional[int] = Field(None, ge=1, le=1440, description="Only if the user said how long it takes")
    times: Optional[int] = Field(None, ge=1, le=7, description="For something to do on several days, e.g. 3 for 'DSA 3 times'")
    kind: Optional[Literal["task", "event"]] = Field(None, description="event = at a set time with other people")
    area: Optional[str] = Field(None, description="e.g. Work, Personal. Reuse existing ones.")


class SavePlanArgs(BaseModel):
    items: List[PlanItem] = Field(..., min_length=1, max_length=20)
    minutes_a_day: Optional[int] = Field(None, ge=10, le=1440, description="Time they have each day, if they said: 90 for 'an hour and a half each evening'")
    period: Optional[Literal["day", "week"]] = None


class AddMemoryArgs(BaseModel):
    content: str = Field(..., description="One short fact in third person, e.g. 'Has a golden retriever named Bruno.' No todos, reminders, schedules or weekly hours.")
    importance: Optional[int] = Field(1, description="1 to 5")


class DeleteMemoryArgs(BaseModel):
    memory_id: ItemId
