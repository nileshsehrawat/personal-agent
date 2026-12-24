import os

# Set before any app module loads the real values from .env. Tests never reach Telegram or Groq.
os.environ.update(TELEGRAM_TOKEN="test", GROQ_API_KEY="test", TELEGRAM_WEBHOOK_SECRET="hook", CRON_SECRET="cron", API_KEY="",
                  ALLOWED_CHAT_IDS=",".join(map(str, range(7000, 7400))), RENDER_EXTERNAL_URL="", TIMEZONE="Asia/Kolkata")
if os.getenv("TEST_DATABASE_URL"):
    os.environ.update(DATABASE_URL=os.environ["TEST_DATABASE_URL"], DB_SSLMODE="require")
