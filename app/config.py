import os
from datetime import datetime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")

# Model used by the agent loop and ask_llm. Change here to switch models.
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
# Used in order when a model hits its rate limit. Comma-separated; each model has its own Groq quota.
LLM_FALLBACK_MODELS = [
    m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "qwen/qwen3.8-27b,openai/gpt-oss-20b").split(",") if m.strip()
]

# Summarises chats and picks up facts in the background. Kept off LLM_MODEL to save its daily quota for chat.
LLM_DIGEST_MODEL = os.getenv("LLM_DIGEST_MODEL", "openai/gpt-oss-20b")

# Telegram sends this in X-Telegram-Bot-Api-Secret-Token. Set it with setWebhook's secret_token.
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET")

# Comma-separated Telegram chat IDs allowed to use the bot. Empty means anyone.
ALLOWED_CHAT_IDS = {
    int(x) for x in os.getenv("ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x
}

# Key for the REST API and debug endpoints (X-API-Key header). Unset means they are disabled.
API_KEY = os.getenv("API_KEY")

# Sent by the external cron service in X-Cron-Secret when it calls /cron/tick.
CRON_SECRET = os.getenv("CRON_SECRET")

# Render sets this. Used to keep the free server awake from ACTIVE_FROM_HOUR until midnight, local time.
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "")
ACTIVE_FROM_HOUR = int(os.getenv("ACTIVE_FROM_HOUR", "8"))

TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))


def now_local() -> datetime:
    """Current time in the user's timezone, naive, to match the naive TIMESTAMP columns."""
    return datetime.now(TIMEZONE).replace(tzinfo=None)
