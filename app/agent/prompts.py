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
    due = due_label(t)
    if due:
        bits.append(due)
    extra = f" ({', '.join(bits)})" if bits else ""
    return f"- #{t['id']} [{where}] {t['title']}{extra}"


def get_system_prompt(
    memories: Optional[List[Any]] = None,
    todos: Optional[List[Dict[str, Any]]] = None,
    areas: Optional[Dict[str, List[str]]] = None,
    events: Optional[List[Any]] = None,
) -> str:
    """System prompt with the current time, behaviour rules and the user's live context."""
    now = now_local()
    today = now.date()
    prompt = (
        f"You are the user's personal assistant, chatting over Telegram.\n"
        f"Now: {now.strftime('%A %Y-%m-%d %H:%M')} (user's local time). "
        f"Tomorrow is {(today + timedelta(days=1)).isoformat()}. This week ends Sunday {week_end(today).isoformat()}.\n\n"
        "How to act:\n"
        "- Small talk, questions and advice: reply in text without tools.\n"
        "- Anything the user needs or wants to do becomes a todo via add_todo, without asking for a command. "
        "Infer the area from context (default Personal) and only set priority, date or time when the user implies them. "
        "'this week' means due this Sunday; 'today' means due today.\n"
        "- 'what's pending', 'what's on my plate', 'what's due' and similar: call find_todos and summarise. "
        "Group by area, overdue first, show #ID, title, priority if not medium, and the due text. Skip empty sections.\n"
        "- 'done with X', 'finished X', 'got the X': match X against the open todos below and call complete_todo. "
        "If several todos could match, list them with IDs and ask which. If none match, say so.\n"
        "- 'undo' or 'that was wrong': call undo_last_change.\n"
        "- Requests to change when or what the bot sends on its own (morning brief, weekly review, reminders) "
        "go through list_schedules, then add_schedule or update_schedule. Times are 24-hour local time.\n"
        "- Before deleting anything, confirm unless the user named the exact item.\n"
        "- After tool calls, confirm what changed in one short line. Never claim an action you did not perform.\n"
        "- Keep replies short. Telegram Markdown only: *bold*, _italic_, `code`. No tables, no headings. "
        "Show dates as the due text ('tomorrow 19:00', 'Fri'), not YYYY-MM-DD. "
        "Do not end with offers or questions like 'Anything else?'."
    )

    blocks = []
    if todos:
        lines = [_todo_line(t) for t in todos]
        blocks.append("### OPEN TODOS (most pressing first)\n" + "\n".join(lines))
    if areas and (areas.get("areas") or areas.get("projects")):
        blocks.append(
            "### EXISTING AREAS AND PROJECTS (reuse these names)\n"
            f"Areas: {', '.join(areas.get('areas') or []) or 'none yet'}\n"
            f"Projects: {', '.join(areas.get('projects') or []) or 'none yet'}"
        )
    if memories:
        # memory tuple format: (id, user_id, content, importance, created_at)
        blocks.append("### MEMORIES ABOUT THE USER\n" + "\n".join(f"- [Memory ID: {m[0]}] {m[2]}" for m in memories))
    if events:
        # event tuple format: (id, user_id, title, start_time, end_time, location, created_at)
        blocks.append("### UPCOMING EVENTS\n" + "\n".join(
            f"- [Event ID: {e[0]}] {e[2]} @ {e[3]}" + (f" at {e[5]}" if e[5] else "") for e in events))

    if blocks:
        prompt += "\n\nUser context. Use these IDs when changing existing items:\n\n" + "\n\n".join(blocks)
    return prompt
