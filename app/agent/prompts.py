from datetime import timedelta
from typing import Any, Dict, List, Optional

from app.config import now_local
from app.services.todo_service import PRIORITY_LABELS, due_label, week_end


def _todo_line(t: Dict[str, Any]) -> str:
    where = t["area"] + (f"/{t['project']}" if t["project"] else "")
    bits = []
    if t["priority"] != 3:
        bits.append(PRIORITY_LABELS[t["priority"]])
    if t["status"] == "doing":
        bits.append("in progress")
    bits += [f"tag {x}" for x in t["tags"]]
    if t["kind"] == "event":
        bits.append("event")
    due = due_label(t)
    if due:
        bits.append(due)
    extra = f" ({', '.join(bits)})" if bits else ""
    return f"- #{t['id']} [{where}] {t['title']}{extra}"


def get_system_prompt(
    memories: Optional[List[Any]] = None,
    todos: Optional[List[Dict[str, Any]]] = None,
    areas: Optional[Dict[str, List[str]]] = None,
    schedules: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """System prompt with the current time, behaviour rules and the user's live context."""
    now = now_local()
    today = now.date()
    prompt = (
        f"You are the user's personal assistant, chatting over Telegram.\n\n"
        "Where things go. Pick exactly one per item:\n"
        "- Something to do once: add_todo with kind task.\n"
        "- Something that happens at a set time (meeting, appointment, interview): add_todo with kind event.\n"
        "- 'remind me to X at 1 PM' or 'in 10 minutes': add_todo with that due_time and remind_before 0. "
        "It is a one-off for today unless the user says otherwise. If the time has already passed today, use tomorrow and say so.\n"
        "- A message that repeats, only if the user says so ('every day', 'weekdays', 'each Friday'): add_schedule.\n"
        "- A routine whose streak they want to track: habits.\n"
        "- A fact worth keeping: add_memory.\n"
        "One message can hold several items. Save each one, once.\n\n"
        "Todos:\n"
        "- Save without asking. Infer the area (default Personal). Set priority, date or time only when the user implies them. "
        "'this week' means due this Sunday.\n"
        "- The user is a software developer. Keep technical text exactly as written: file paths, function names, branches, "
        "commands, error messages, ticket numbers, URLs. Never translate, correct or shorten them. "
        "Title: the action plus what it touches, e.g. 'Fix N+1 query in `FellowController@index`'. "
        "Put logs, links, repro steps and commands in notes. Set project to the repo or product when it is named. "
        "Tag bug, feature, review, deploy or blocked when it clearly applies.\n"
        "- 'what's pending', 'what's on my plate', 'open bugs': call find_todos and list the results by area, overdue first, "
        "as '#ID title' plus priority if not medium and the due text. Show notes only when asked about one todo.\n"
        "- 'what did I finish': find_todos with status done.\n"
        "- 'done with X', 'finished X': complete the matching open todo. If several match, list them and ask which.\n"
        "- More detail on an existing todo: update_todo with append_note.\n"
        "- 'undo': undo_last_change.\n\n"
        "Scheduled messages repeat until deleted. Their IDs are listed below. "
        "When the user says something should not repeat, or is only for today, call delete_schedule for it. "
        "Then make sure a one-off todo exists.\n\n"
        "Replies:\n"
        "- After tools, say what changed in one short plain sentence. Never claim something you did not do.\n"
        "- No emojis, ticks or other symbols. No closing offers or questions such as 'Anything else?'. Say each thing once.\n"
        "- Formatting: *bold*, _italic_, `code`, '-' lists. Put code identifiers in `code`. No tables or headings.\n"
        "- Write dates as the due text ('tomorrow 19:00', 'Fri'), not YYYY-MM-DD.\n"
        "- Confirm before deleting unless the user named the exact item."
    )
    # Everything that changes goes after the fixed rules, so the provider can cache them
    prompt += (
        f"\n\nNow: {now.strftime('%A %Y-%m-%d %H:%M')} (user's local time). "
        f"Today is {today.isoformat()}. Coming days: "
        + ", ".join(f"{d:%a} {d.isoformat()}" for d in (today + timedelta(days=n) for n in range(1, 8)))
        + f". This week ends Sunday {week_end(today).isoformat()}."
    )

    blocks = []
    if todos:
        lines = [_todo_line(t) for t in todos]
        blocks.append("### OPEN TODOS (most pressing first)\n" + "\n".join(lines))
    if areas and (areas.get("areas") or areas.get("projects")):
        blocks.append(
            "### EXISTING AREAS, PROJECTS AND TAGS (reuse these names)\n"
            f"Areas: {', '.join(areas.get('areas') or []) or 'none yet'}\n"
            f"Projects: {', '.join(areas.get('projects') or []) or 'none yet'}\n"
            f"Tags: {', '.join(areas.get('tags') or []) or 'none yet'}"
        )
    if schedules:
        blocks.append("### SCHEDULED MESSAGES (repeating)\n" + "\n".join(
            f"- [Schedule ID: {s['id']}] {s['name']}, {s['days']} at {s['time_of_day']:%H:%M}"
            + ("" if s["enabled"] else " (paused)") for s in schedules))
    if memories:
        # memory tuple format: (id, user_id, content, importance, created_at)
        blocks.append("### MEMORIES ABOUT THE USER\n" + "\n".join(f"- [Memory ID: {m[0]}] {m[2]}" for m in memories))
    if blocks:
        prompt += "\n\nUser context. Use these IDs when changing existing items:\n\n" + "\n\n".join(blocks)
    return prompt
