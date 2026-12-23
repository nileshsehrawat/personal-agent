import logging
import os
import secrets
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from typing import Optional

from app.config import ALLOWED_CHAT_IDS, API_KEY, TELEGRAM_WEBHOOK_SECRET

from app.llm_service import ask_llm
from app.telegram_service import send_message, send_typing
from app.db_service import init_db
from app.agent import run_agent
from app.services import (
    user_service,
    task_service,
    habit_service,
    event_service,
    memory_service,
    chat_history_service
)
from app.schemas import (
    TaskCreate, TaskResponse,
    HabitCreate, HabitResponse,
    EventCreate, EventResponse,
    MemoryCreate, MemoryResponse
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if not TELEGRAM_WEBHOOK_SECRET:
    logger.warning("TELEGRAM_WEBHOOK_SECRET not set: webhook accepts requests from anyone.")
if not ALLOWED_CHAT_IDS:
    logger.warning("ALLOWED_CHAT_IDS not set: any Telegram user can use the bot.")

app = FastAPI(title="Personal Agent API")


def require_api_key(x_api_key: Optional[str] = Header(None)):
    """REST and debug endpoints need X-API-Key. With API_KEY unset they are disabled."""
    if not API_KEY:
        raise HTTPException(status_code=503, detail="REST API disabled: API_KEY not configured")
    if not x_api_key or not secrets.compare_digest(x_api_key, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")


api = APIRouter(dependencies=[Depends(require_api_key)])

# Initialize database on startup
init_db()

@app.get("/")
def root():
    return {"status": "running", "message": "Personal Agent API is active"}

# --- COMMAND ROUTER ---
def handle_command(command_text: str, user_id: int, username: str):
    parts = command_text.split(" ", 1)
    cmd = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    if cmd == "/start":
        chat_history_service.clear_chat_history(user_id)
        return (
            f"Hello {username}! I'm your Personal Agent.\n\n"
            "*Commands Index:*\n"
            "📅 /today - Daily overview\n\n"
            "*Tasks*\n"
            "📝 /tasks - List pending\n"
            "➕ /addtask <title>\n"
            "✅ /done <id> - Complete\n"
            "❌ /deltask <id> - Delete\n\n"
            "*Habits*\n"
            "🔥 /habits - List habits & streaks\n"
            "➕ /addhabit <name>\n"
            "🪵 /log <id> - Mark as done today\n\n"
            "*Events*\n"
            "📅 /events - List upcoming\n"
            "➕ /addevent <title> | <time>\n\n"
            "*Memories*\n"
            "💡 /memories - List saved\n"
            "➕ /addmemory <text>\n"
            "🗑️ /delmemory <id>"
        )

    if cmd == "/today":
        tasks = task_service.list_tasks(user_id, status='pending')
        events = event_service.upcoming_events(user_id, limit=3)
        habits = habit_service.list_habits(user_id)
        memories = memory_service.list_memories(user_id)

        summary = f"Good Day, {username}!\n\n"
        
        summary += "📝 *Tasks*\n"
        if tasks:
            summary += "\n".join([f"• [{t[0]}] {t[2]}" for t in tasks])
        else:
            summary += "No pending tasks."
        
        summary += "\n\n📅 *Upcoming Events*\n"
        if events:
            summary += "\n".join([f"• {e[2]} ({e[3]})" for e in events])
        else:
            summary += "No upcoming events."

        summary += "\n\n🔥 *Habit Streaks*\n"
        if habits:
            habit_list = []
            for h in habits:
                streak = habit_service.get_streak(h[0])
                habit_list.append(f"[{h[0]}] {h[2]}: {streak} days")
            summary += "\n".join(habit_list)
        else:
            summary += "No habits tracked."

        summary += "\n\n💡 *Memories*\n"
        if memories:
            summary += "\n".join([f"• [{m[0]}] {m[2]}" for m in memories[:3]])
        else:
            summary += "No memories yet."
            
        return summary

    # --- TASK COMMANDS ---
    if cmd == "/addtask":
        if not args: return "Usage: /addtask <task title>"
        task_id = task_service.create_task(user_id, args)
        return f"✅ Task added! (ID: {task_id})"

    if cmd == "/tasks":
        tasks = task_service.list_tasks(user_id, status='pending')
        if not tasks: return "You have no pending tasks."
        return "*Your Tasks:*\n" + "\n".join([f"`{t[0]}`. {t[2]}" for t in tasks])

    if cmd == "/done":
        if not args: return "Usage: /done <id>"
        try:
            success = task_service.complete_task(user_id, int(args))
            return "✅ Task marked as completed!" if success else "❌ Task not found."
        except ValueError: return "Please provide a valid numeric ID."

    if cmd == "/deltask":
        if not args: return "Usage: /deltask <id>"
        try:
            success = task_service.delete_task(user_id, int(args))
            return "🗑️ Task deleted." if success else "❌ Task not found."
        except ValueError: return "Please provide a valid numeric ID."

    # --- HABIT COMMANDS ---
    if cmd == "/addhabit":
        if not args: return "Usage: /addhabit <name>"
        habit_id = habit_service.create_habit(user_id, args)
        return f"🔥 Habit '{args}' created! (ID: {habit_id})"

    if cmd == "/habits":
        habits = habit_service.list_habits(user_id)
        if not habits: return "No habits tracked. Use /addhabit"
        resp = "*Your Habits:*\n"
        for h in habits:
            streak = habit_service.get_streak(h[0])
            resp += f"`{h[0]}`. {h[2]} (Streak: {streak})\n"
        return resp

    if cmd == "/log":
        if not args: return "Usage: /log <id>. See /habits for IDs."
        try:
            success = habit_service.log_habit(user_id, int(args))
            return "🪵 Habit logged for today!" if success else "❌ Already logged today or invalid ID."
        except ValueError: return "Please provide a valid numeric ID."

    # --- EVENT COMMANDS ---
    if cmd == "/addevent":
        if "|" not in args: return "Usage: /addevent Title | Time (e.g. Gym | 18:00)"
        try:
            title, time = [i.strip() for i in args.split("|")]
            event_id = event_service.create_event(user_id, title, time)
            return f"📅 Event added! (ID: {event_id})"
        except: return "Error adding event. Use format: Title | Time"

    if cmd == "/events":
        events = event_service.list_events(user_id)
        if not events: return "No events scheduled."
        return "*Upcoming Events:*\n" + "\n".join([f"• {e[2]} @ {e[3]}" for e in events])

    # --- MEMORY COMMANDS ---
    if cmd == "/addmemory":
        if not args: return "Usage: /addmemory <content>"
        mem_id = memory_service.add_memory(user_id, args)
        return f"💡 Memory saved! (ID: {mem_id})"

    if cmd == "/memories":
        mems = memory_service.list_memories(user_id)
        if not mems: return "No memories saved."
        return "*Your Memories:*\n" + "\n".join([f"`{m[0]}`. {m[2]}" for m in mems])

    if cmd == "/delmemory":
        if not args: return "Usage: /delmemory <id>"
        try:
            success = memory_service.delete_memory(user_id, int(args))
            return "🗑️ Memory removed." if success else "❌ Memory not found."
        except ValueError: return "Please provide a valid numeric ID."

    return None

# --- TELEGRAM WEBHOOK ---
@app.get("/webhook")
def webhook_info():
    return {"message": "Telegram Webhook is active and waiting for POST requests."}

def process_message(chat_id: int, username: str, message_text: str):
    """Runs in the background so the webhook returns to Telegram at once."""
    try:
        user_id = user_service.get_or_create_user(chat_id, username)

        if message_text.startswith("/"):
            response = handle_command(message_text, user_id, username)
            if response:
                send_message(chat_id, response)
                return

        # Everything else goes to the agent, which decides whether to chat or call tools
        send_typing(chat_id)
        send_message(chat_id, run_agent(message_text, user_id))
    except Exception:
        logger.exception("Error processing Telegram message")
        send_message(chat_id, "Something went wrong on my side. Try again in a moment.")


@app.post("/webhook")
async def telegram_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_telegram_bot_api_secret_token: Optional[str] = Header(None),
):
    if TELEGRAM_WEBHOOK_SECRET and not secrets.compare_digest(
        x_telegram_bot_api_secret_token or "", TELEGRAM_WEBHOOK_SECRET
    ):
        raise HTTPException(status_code=403, detail="Bad secret token")

    data = await request.json()
    message = data.get("message")
    if not message or not message.get("text"):
        return {"ok": True}

    chat = message["chat"]
    chat_id = chat["id"]
    if ALLOWED_CHAT_IDS and chat_id not in ALLOWED_CHAT_IDS:
        logger.warning(f"Ignored message from unlisted chat {chat_id}")
        return {"ok": True}

    username = chat.get("username", chat.get("first_name", "User"))
    background_tasks.add_task(process_message, chat_id, username, message["text"])
    return {"ok": True}

# --- REST API ENDPOINTS ---
@api.post("/tasks", response_model=int)
def create_task_endpoint(task: TaskCreate):
    return task_service.create_task(task.user_id, task.title, task.description, task.due_date)

@api.get("/tasks/{user_id}")
def list_tasks_endpoint(user_id: int, status: Optional[str] = None):
    return task_service.list_tasks(user_id, status)

@api.put("/tasks/{task_id}/complete")
def complete_task_endpoint(task_id: int, user_id: int):
    success = task_service.complete_task(user_id, task_id)
    if not success:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"message": "Task marked as completed"}

@api.delete("/tasks/{task_id}")
def delete_task_endpoint(task_id: int, user_id: int):
    success = task_service.delete_task(user_id, task_id)
    if not success:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"message": "Task deleted successfully"}

@api.post("/habits", response_model=int)
def create_habit_endpoint(habit: HabitCreate):
    return habit_service.create_habit(habit.user_id, habit.name, habit.frequency)

@api.get("/habits/{user_id}")
def list_habits_endpoint(user_id: int):
    return habit_service.list_habits(user_id)

@api.post("/habits/{habit_id}/log")
def log_habit_endpoint(habit_id: int, user_id: int):
    success = habit_service.log_habit(user_id, habit_id)
    if not success:
        return {"message": "Already logged today or habit not found"}
    return {"message": "Habit logged successfully"}

@api.get("/habits/{habit_id}/streak")
def get_habit_streak_endpoint(habit_id: int):
    streak = habit_service.get_streak(habit_id)
    return {"habit_id": habit_id, "streak": streak}

@api.post("/events", response_model=int)
def create_event_endpoint(event: EventCreate):
    return event_service.create_event(event.user_id, event.title, event.start_time, event.end_time, event.location)

@api.get("/events/{user_id}")
def list_events_endpoint(user_id: int):
    return event_service.list_events(user_id)

@api.get("/events/{user_id}/upcoming")
def upcoming_events_endpoint(user_id: int, limit: int = 5):
    return event_service.upcoming_events(user_id, limit)

@api.post("/memories", response_model=int)
def create_memory_endpoint(memory: MemoryCreate):
    return memory_service.add_memory(memory.user_id, memory.content, memory.importance)

@api.get("/memories/{user_id}")
def list_memories_endpoint(user_id: int):
    return memory_service.list_memories(user_id)

@api.delete("/memories/{memory_id}")
def delete_memory_endpoint(memory_id: int, user_id: int):
    success = memory_service.delete_memory(user_id, memory_id)
    if not success:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"message": "Memory deleted successfully"}

@api.get("/test")
def test():
    answer = ask_llm("Say hello in one sentence")
    return {"response": answer}

@api.get("/agent_test")
def agent_test(message: str, user_id: int):
    answer = run_agent(message, user_id)
    return {"response": answer}


app.include_router(api)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
