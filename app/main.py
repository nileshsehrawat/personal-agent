import logging
import os
import secrets
from contextlib import asynccontextmanager
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from typing import Optional

from app.config import ALLOWED_CHAT_IDS, API_KEY, CRON_SECRET, TELEGRAM_WEBHOOK_SECRET, now_local

from app.llm_service import ask_llm
from app.telegram_service import (
    answer_callback, checklist_ids, checklist_keyboard, edit_buttons, is_left_today, send_message, send_typing
)
from app import keepalive, scheduler
from app.cards import card_list, expand_cards, grouped_cards, listed_ids, todo_card
from app.db_service import init_db
from app.agent import run_agent
from app.agent.digest import digest_chat
from app.services import (
    user_service,
    todo_service,
    habit_service,
    memory_service,
    chat_history_service
)
from app.schemas import (
    TodoCreate,
    HabitCreate, HabitResponse,
    MemoryCreate, MemoryResponse
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

if not TELEGRAM_WEBHOOK_SECRET:
    logger.warning("TELEGRAM_WEBHOOK_SECRET not set: webhook accepts requests from anyone.")
if not ALLOWED_CHAT_IDS:
    logger.warning("ALLOWED_CHAT_IDS not set: any Telegram user can use the bot.")

STARTED_AT = now_local()
_last_cron_at = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = keepalive.start()
    yield
    stop.set()


app = FastAPI(title="Personal Agent API", lifespan=lifespan)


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
    # Render sets RENDER_GIT_COMMIT, so this shows which deploy is live
    return {
        "status": "running",
        "message": "Personal Agent API is active",
        "commit": os.getenv("RENDER_GIT_COMMIT", "")[:7],
        # If last_cron stays empty, the cron service is not getting through
        "started": f"{STARTED_AT:%Y-%m-%d %H:%M}",
        "last_cron": f"{_last_cron_at:%Y-%m-%d %H:%M}" if _last_cron_at else None,
    }

# --- COMMAND ROUTER ---
def handle_command(command_text: str, user_id: int, username: str):
    parts = command_text.split(" ", 1)
    cmd = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    if cmd == "/start":
        chat_history_service.clear_chat_history(user_id)
        return (
            f"Hey {username}, I'm Ghost. Just text me like you'd text a person: \"remind me to pay rent Friday\", "
            "\"what's on my plate?\", \"done with the report\". I'll keep track and nudge you on time, "
            "and I remember what you tell me about yourself.\n\n"
            "Fresh chat from here. Your todos and memories are still saved.\n\n"
            "Shortcuts that work even when the AI limit is used up:\n"
            "/today, /todos, /add <title>, /done <id>, /del <id>, /undo\n"
            "/habits, /addhabit <name>, /log <id>, /events\n"
            "/memories, /addmemory <text>, /delmemory <id>"
        )

    if cmd == "/today":
        todos = todo_service.find_todos(user_id, status="open", window="today", kind="task")
        events = todo_service.find_todos(user_id, status="open", kind="event", limit=3)
        habits = habit_service.list_habits(user_id)

        summary = f"Good day, {username}!\n\n📝 *Todos for today*\n"
        summary += card_list(todos) if todos else "Nothing due today."
        summary += "\n\n📅 *Upcoming events*\n"
        summary += card_list(events) if events else "No upcoming events."
        summary += "\n\n🔥 *Habit streaks*\n"
        summary += "\n".join(f"[{h[0]}] {h[2]}: {habit_service.get_streak(h[0])} days" for h in habits) if habits else "No habits tracked."
        return summary

    # --- TODO COMMANDS ---
    if cmd in ("/add", "/addtask"):
        if not args: return "Usage: /add <title>"
        todo = todo_service.add_todo(user_id, args)
        return "Added.\n\n" + todo_card(todo)

    if cmd in ("/todos", "/tasks"):
        todos = todo_service.find_todos(user_id, status="open")
        if not todos: return "No open todos."
        return grouped_cards(todos, "Open todos")

    if cmd in ("/done", "/del", "/deltask"):
        if not args: return f"Usage: {cmd} <id>"
        try:
            todo_id = int(args.strip().lstrip("#"))
        except ValueError:
            return "Please provide a numeric ID."
        if cmd == "/done":
            todo = todo_service.complete_todo(user_id, todo_id)
            return f"Done: {todo['title']}" if todo else "Todo not found."
        return "🗑️ Todo deleted." if todo_service.delete_todo(user_id, todo_id) else "❌ Todo not found."

    if cmd == "/undo":
        return todo_service.undo_last(user_id) or "Nothing to undo from the last 10 minutes."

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
    if cmd == "/events":
        events = todo_service.find_todos(user_id, status="open", kind="event")
        if not events: return "No upcoming events."
        return grouped_cards(events, "Upcoming events")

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
            memory = next((m for m in memory_service.list_memories(user_id) if m[0] == int(args)), None)
            if not memory: return "Memory not found."
            memory_service.delete_memory(user_id, memory[0])
            # Commands aren't in the chat history. Without this the digest could learn the fact again.
            chat_history_service.add_chat_message(user_id, "user", f"Forget this about me: {memory[2]}")
            return f"Forgotten: {memory[2]}"
        except ValueError: return "Please provide a valid numeric ID."

    return None

# --- TELEGRAM WEBHOOK ---
MAX_CHECKLIST = 10

@app.get("/webhook")
def webhook_info():
    return {"message": "Telegram Webhook is active and waiting for POST requests."}

def _checklist(user_id: int, ids, open_only: bool = False):
    """Checklist buttons for these todos as they are now. Events are left out, they end by themselves."""
    todos = [t for t in todo_service.get_todos(user_id, ids)
             if t["kind"] == "task" and not (open_only and t["status"] == "done")]
    return checklist_keyboard(todos[:MAX_CHECKLIST], now_local().date())


def _checklist_tap(user_id: int, action: str, todo_id: int, ids) -> str:
    if action == "x":
        todo = todo_service.toggle_done(user_id, todo_id)
        if not todo:
            return "Todo not found"
        return f"{'Done' if todo['status'] == 'done' else 'Reopened'}: {todo['title']}"
    today = now_local().date()
    left = [t for t in todo_service.get_todos(user_id, ids) if is_left_today(t, today)]
    for t in left:
        todo_service.snooze_todo(user_id, t["id"], days=1)
    return f"Moved {len(left)} to tomorrow"


def process_message(chat_id: int, username: str, message_text: str):
    """Runs in the background so the webhook returns to Telegram at once."""
    try:
        user_id = user_service.get_or_create_user(chat_id, username)

        if message_text.startswith("/"):
            response = handle_command(message_text, user_id, username)
            if response:
                ids = [t["id"] for t in todo_service.find_todos(user_id)] if message_text.split()[0] in ("/todos", "/tasks", "/today") else []
                send_message(chat_id, response, reply_markup=_checklist(user_id, ids, open_only=True))
                return

        # Everything else goes to the agent, which decides whether to chat or call tools
        send_typing(chat_id)
        reply = run_agent(message_text, user_id)
        ids = listed_ids(reply)
        send_message(chat_id, expand_cards(reply, todo_service.get_todos(user_id, ids)), reply_markup=_checklist(user_id, ids, open_only=True))
        scheduler.arm()  # the message may have added a reminder due soon
        digest_chat(user_id)
    except Exception:
        logger.exception("Error processing Telegram message")
        send_message(chat_id, "Something went wrong on my side. Try again in a moment.")


def process_callback(callback: dict):
    """Handles a button tap. Reminders: t:d (done), t:h (+1 hour), t:t (tomorrow). Checklists: c:x (toggle), c:m (move the rest)."""
    callback_id = callback["id"]
    msg = callback.get("message", {})
    chat_id = msg.get("chat", {}).get("id")
    try:
        kind, action, raw_id = callback.get("data", "").split(":")
        todo_id = int(raw_id)
        if kind not in ("t", "c"):
            raise ValueError
    except ValueError:
        answer_callback(callback_id, "Unknown button")
        return
    try:
        user = user_service.get_user_by_telegram_id(chat_id)
        if not user:
            answer_callback(callback_id, "Unknown user")
            return
        user_id = user[0]
        if kind == "c":
            ids = checklist_ids(msg.get("reply_markup"))
            answer_callback(callback_id, _checklist_tap(user_id, action, todo_id, ids))
            edit_buttons(chat_id, msg["message_id"], _checklist(user_id, ids))
            scheduler.arm()
            return
        if action == "d":
            todo = todo_service.complete_todo(user_id, todo_id)
            note = f"Done: {todo['title']}" if todo else "Todo not found"
        elif action == "h":
            todo = todo_service.snooze_todo(user_id, todo_id, hours=1)
            note = f"Moved to {todo_service.due_label(todo)}" if todo else "Todo not found"
        elif action == "t":
            todo = todo_service.snooze_todo(user_id, todo_id, days=1)
            note = f"Moved to {todo_service.due_label(todo)}" if todo else "Todo not found"
        else:
            answer_callback(callback_id, "Unknown button")
            return
        answer_callback(callback_id, note)
        # Drop this todo's row so the remaining buttons stay accurate
        rows = (msg.get("reply_markup") or {}).get("inline_keyboard", [])
        kept = [r for r in rows if not any(b.get("callback_data", "").endswith(f":{todo_id}") for b in r)]
        edit_buttons(chat_id, msg["message_id"], {"inline_keyboard": kept} if kept else None)
        scheduler.arm()
    except Exception:
        logger.exception("Error handling button")
        answer_callback(callback_id, "Something went wrong")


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

    callback = data.get("callback_query")
    if callback:
        chat_id = callback.get("message", {}).get("chat", {}).get("id")
        if ALLOWED_CHAT_IDS and chat_id not in ALLOWED_CHAT_IDS:
            return {"ok": True}
        background_tasks.add_task(process_callback, callback)
        return {"ok": True}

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

# --- CRON ---
@app.api_route("/cron/tick", methods=["GET", "POST"])
def cron_tick(request: Request, background_tasks: BackgroundTasks, x_cron_secret: Optional[str] = Header(None)):
    """Called every 10 minutes by an external cron service. Sends due reminders and scheduled messages."""
    if not CRON_SECRET:
        raise HTTPException(status_code=503, detail="Cron disabled: CRON_SECRET not configured")
    if not x_cron_secret or not secrets.compare_digest(x_cron_secret.strip(), CRON_SECRET):
        # Header names only, never values, to debug cron services that drop or rename the header
        logger.warning(
            f"Cron auth failed from {request.client.host if request.client else '?'}: "
            f"x-cron-secret {'missing' if x_cron_secret is None else f'present, length {len(x_cron_secret)}'}; "
            f"headers received: {sorted(request.headers.keys())}"
        )
        raise HTTPException(status_code=401, detail="Invalid cron secret")
    global _last_cron_at
    _last_cron_at = now_local()
    background_tasks.add_task(scheduler.tick)
    return {"ok": True}


# --- REST API ENDPOINTS ---
@api.post("/todos")
def create_todo_endpoint(todo: TodoCreate):
    data = todo.model_dump()
    return todo_service.to_public(todo_service.add_todo(data.pop("user_id"), **data))

@api.get("/todos/{user_id}")
def list_todos_endpoint(user_id: int, status: str = "open", window: str = "all"):
    return [todo_service.to_public(t) for t in todo_service.find_todos(user_id, status=status, window=window)]

@api.put("/todos/{todo_id}/complete")
def complete_todo_endpoint(todo_id: int, user_id: int):
    todo = todo_service.complete_todo(user_id, todo_id)
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo_service.to_public(todo)

@api.delete("/todos/{todo_id}")
def delete_todo_endpoint(todo_id: int, user_id: int):
    if not todo_service.delete_todo(user_id, todo_id):
        raise HTTPException(status_code=404, detail="Todo not found")
    return {"message": "Todo deleted"}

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
