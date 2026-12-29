import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
# Checks the database server's certificate. Set to "require" only for a local Postgres with its own certificate.
DB_SSLMODE = os.getenv("DB_SSLMODE", "verify-full")

# Main chat model. Change here to switch models.
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
# Used in order when a model hits its rate limit. Comma-separated; each model has its own Groq quota.
LLM_FALLBACK_MODELS = [
    m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "qwen/qwen3.8-27b,openai/gpt-oss-20b").split(",") if m.strip()
]

# Summarises chats and picks up facts in the background. Kept off LLM_MODEL to save its daily quota for chat.
LLM_DIGEST_MODEL = os.getenv("LLM_DIGEST_MODEL", "openai/gpt-oss-20b")

# Sorts new mail. LLM_MODEL comes last, so sorting leaves its 8,000 tokens a minute to the chat.
LLM_MAIL_MODELS = list(dict.fromkeys([*LLM_FALLBACK_MODELS, LLM_MODEL]))

# Telegram sends this in X-Telegram-Bot-Api-Secret-Token. Set it with setWebhook's secret_token.
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET")

# Comma-separated Telegram user IDs allowed to use the bot. Empty means nobody.
try:
    ALLOWED_CHAT_IDS = {int(x) for x in os.getenv("ALLOWED_CHAT_IDS", "").replace(" ", "").split(",") if x}
except ValueError:
    ALLOWED_CHAT_IDS = set()  # setup_problems() reports it

# Key for the REST API and debug endpoints (X-API-Key header). Unset means they are disabled.
API_KEY = os.getenv("API_KEY")

# Sent by the external cron service in X-Cron-Secret when it calls /cron/tick.
CRON_SECRET = os.getenv("CRON_SECRET")

# iCloud "Public Calendar" links, comma-separated. Whoever has one can read that calendar, so treat them like passwords.
CALENDAR_ICS_URLS = [u.strip() for u in os.getenv("CALENDAR_ICS_URLS", "").split(",") if u.strip()]



def _named_urls(value: str) -> dict:
    """'main=https://..., college=https://...' as a dict. A URL without a name gets 'mail 1', 'mail 2'."""
    found = {}
    for part in (p.strip() for p in value.split(",")):
        name, _, url = part.partition("=") if not part.startswith("https://") else ("", "", part)
        if url.strip():
            found[name.strip()[:20] or f"mail {len(found) + 1}"] = url.strip()
    return found


# The script in each Gmail account, see google/mail.gs, and the key they expect. Both are secrets: together they show new mail.
MAIL_SCRIPTS = _named_urls(os.getenv("MAIL_SCRIPTS", ""))
MAIL_KEY = os.getenv("MAIL_KEY", "").strip()

# Render sets this. Used to keep the free server awake from ACTIVE_FROM_HOUR until midnight, local time.
PUBLIC_URL = os.getenv("RENDER_EXTERNAL_URL", "")
ACTIVE_FROM_HOUR = int(os.getenv("ACTIVE_FROM_HOUR", "8"))

TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))


def setup_problems() -> list:
    """The required variables that are missing or unusable. Names only: values must not reach the logs."""
    problems = [name for name in ("TELEGRAM_TOKEN", "GROQ_API_KEY", "DATABASE_URL", "TELEGRAM_WEBHOOK_SECRET", "ALLOWED_CHAT_IDS")
                if not os.getenv(name, "").strip()]
    if not ALLOWED_CHAT_IDS and "ALLOWED_CHAT_IDS" not in problems:
        problems.append("ALLOWED_CHAT_IDS (must be numbers separated by commas)")
    if "DATABASE_URL" not in problems and not re.match(r"postgres(?:ql)?://", DATABASE_URL):  # the driver's error would show the password
        problems.append("DATABASE_URL (must start with postgresql://, without quotes)")
    return problems


def now_local() -> datetime:
    """Current time in the user's timezone, naive, to match the naive TIMESTAMP columns."""
    return datetime.now(TIMEZONE).replace(tzinfo=None)
