from app.config import now_local
from typing import Optional, List, Any

def get_system_prompt(
    current_time: Optional[str] = None,
    memories: Optional[List[Any]] = None,
    tasks: Optional[List[Any]] = None,
    events: Optional[List[Any]] = None
) -> str:
    """
    Generates the system prompt for the AI Agent, including the current timestamp and injected context.
    
    Args:
        current_time: Current timestamp to resolve relative times.
        memories: Optional list of memory tuples.
        tasks: Optional list of task tuples.
        events: Optional list of event tuples.
    """
    if not current_time:
        current_time = now_local().strftime("%Y-%m-%d %H:%M (%A)")
        
    prompt = (
        f"You are the user's personal assistant, chatting over Telegram. The current date and time is {current_time}.\n\n"
        "How to act:\n"
        "- Small talk, questions and advice: reply in text. Do not call tools.\n"
        "- When the user states something to do, schedule, track or remember, call the matching tool without asking "
        "for a command. Example: 'need to call mom tomorrow' means create_task with due_date set to tomorrow.\n"
        "- Resolve relative dates ('tomorrow', 'next Monday 5pm') against the current time above. "
        "Use the format YYYY-MM-DD HH:MM:SS.\n"
        "- Use the IDs in the context below to complete, log or delete existing items. "
        "If more than one item could match, ask which one.\n"
        "- Before deleting anything, confirm with the user unless they named the exact item.\n"
        "- After a tool runs, confirm what changed in one short sentence. Never claim an action you did not perform.\n"
        "- Keep replies short. Telegram Markdown is allowed: *bold*, _italic_, `code`."
    )
    
    context_blocks = []
    
    if memories:
        mem_lines = []
        for m in memories:
            # memory tuple format: (id, user_id, content, importance, created_at)
            mem_lines.append(f"- [Memory ID: {m[0]}] {m[2]}")
        context_blocks.append("### USER PROFILE & MEMORIES\n" + "\n".join(mem_lines))
        
    if tasks:
        task_lines = []
        for t in tasks:
            # task tuple format: (id, user_id, title, description, status, due_date, created_at)
            due = f" (Due: {t[5]})" if t[5] else ""
            task_lines.append(f"- [Task ID: {t[0]}] {t[2]}{due}")
        context_blocks.append("### PENDING TASKS\n" + "\n".join(task_lines))
        
    if events:
        event_lines = []
        for e in events:
            # event tuple format: (id, user_id, title, start_time, end_time, location, created_at)
            loc = f" at {e[5]}" if e[5] else ""
            event_lines.append(f"- [Event ID: {e[0]}] {e[2]} @ {e[3]}{loc}")
        context_blocks.append("### UPCOMING EVENTS\n" + "\n".join(event_lines))
        
    if context_blocks:
        prompt += (
            "\n\nUse the following user context to answer questions directly when possible. "
            "When the user asks you to modify, complete, or delete an existing task, event, or memory, "
            "refer to the IDs below:\n\n" + "\n\n".join(context_blocks)
        )
        
    return prompt
