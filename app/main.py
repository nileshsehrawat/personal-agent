"""The web server: checks who is calling, stores the update, answers. The work happens in handlers.py."""
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response

from app.config import setup_problems

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Before the other imports, one of which needs the Groq key, and before the database is touched.
# Exiting makes the deploy fail, so Render keeps the version that works.
if setup_problems():
    logger.critical(f"Not starting. Set these environment variables: {', '.join(setup_problems())}")
    raise SystemExit(1)

from app import calendar_feed, calendar_out, delivery, done_log, inbox, keepalive, mail
from app.api import api, same_secret
from app.config import ALLOWED_CHAT_IDS, API_KEY, CRON_SECRET, TELEGRAM_WEBHOOK_SECRET, now_local
from app.db_service import close_idle, init_db
from app.logs import log_failure
from app.services import user_service

MAX_BODY = 256 * 1024
MAX_CONNECTIONS = 200  # so a flood can't use up the free server's memory
FINISH_SECONDS = 20  # Render allows 30 between asking a server to stop and killing it
STARTED_AT = now_local()
_last_cron_at = None
calendar_out.keep_out_of_logs()

if not CRON_SECRET:
    logger.warning("CRON_SECRET IS NOT SET: /cron/tick is off, so nothing but the server itself keeps it awake and on time.")


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = threading.Event()
    workers = inbox.start(stop)
    keepalive.start(stop)
    calendar_feed.start(stop)
    yield
    stop.set()
    inbox.finish_up()
    until = time.monotonic() + FINISH_SECONDS
    for w in workers:  # let the current message finish
        await run_in_threadpool(w.join, max(0, until - time.monotonic()))
    close_idle()


class LimitBody:
    """Counts a request's body as it is read and refuses it past MAX_BODY. Nothing is read before the caller is checked."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        size = 0

        async def limited():
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_BODY:
                raise HTTPException(status_code=413, detail="Too large", headers={"Connection": "close"})
            return message
        await self.app(scope, limited if scope["type"] == "http" else receive, send)


init_db()
try:
    mail.connect()
except Exception as e:  # reminders matter more than mail
    log_failure(logger, "Mail not connected", e)
app = FastAPI(title="Personal Agent API", lifespan=lifespan, **({} if API_KEY else {"docs_url": None, "redoc_url": None, "openapi_url": None}))
app.add_middleware(LimitBody)
if API_KEY:
    app.include_router(api)


@app.get("/")
def root():
    return {
        "status": "running",
        # Render sets RENDER_GIT_COMMIT, so this shows which deploy is live
        "commit": os.getenv("RENDER_GIT_COMMIT", "")[:7],
        # If last_cron stays empty, the cron service is not getting through
        "started": f"{STARTED_AT:%Y-%m-%d %H:%M}",
        "last_cron": f"{_last_cron_at:%Y-%m-%d %H:%M}" if _last_cron_at else None,
        "calendar": calendar_feed.status,
        "mail": mail.status,
    }


@app.post("/webhook")
async def telegram_webhook(request: Request, x_telegram_bot_api_secret_token: Optional[str] = Header(None)):
    if not TELEGRAM_WEBHOOK_SECRET or not ALLOWED_CHAT_IDS:
        raise HTTPException(status_code=503, detail="Not configured")
    if not same_secret(x_telegram_bot_api_secret_token, TELEGRAM_WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Bad secret token")
    try:
        update = json.loads(await request.body())
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad JSON")
    kind, payload = _read(update)
    if kind:
        # If this fails, Telegram gets a 500 and sends the update again
        await run_in_threadpool(inbox.store, update["update_id"], kind, payload)
    return {"ok": True}


def _read(update):
    """The parts of an update the bot needs, or (None, None) if it isn't for us. Private chats with a listed user only."""
    if not isinstance(update, dict):
        return None, None
    tap, message = update.get("callback_query"), update.get("message")
    chat = ((tap or {}).get("message") or message or {}).get("chat") or {}
    sender = ((tap or message or {}).get("from") or {}).get("id")
    if not isinstance(update.get("update_id"), int) or chat.get("id") != sender or sender not in ALLOWED_CHAT_IDS:
        return None, None
    if tap:
        return "tap", {"id": tap["id"], "chat_id": sender, "data": tap.get("data") or "",
                       "message_id": tap["message"]["message_id"], "reply_markup": tap["message"].get("reply_markup")}
    text = message.get("text") or message.get("caption") or ""
    if text or any(kind in message for kind in ("photo", "voice", "audio", "video", "video_note", "document", "sticker", "location", "contact")):
        return "message", {"chat_id": sender, "text": text, "username": chat.get("first_name") or chat.get("username"),
                           "forwarded": "forward_origin" in message}
    return None, None


@app.api_route("/calendar/{token}", methods=["GET", "HEAD"])
def calendar(token: str):
    """The user's todos for their iPhone: a page to subscribe from, and with .ics the calendar itself. The token is the key."""
    feed = token.endswith(".ics")
    token = token.removesuffix(".ics")
    user_id = calendar_out.owner(token, fetched=feed)
    if not user_id:
        raise HTTPException(status_code=404, detail="Not found")
    headers = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}
    return Response(calendar_out.build(user_id), media_type="text/calendar", headers=headers) if feed else \
        HTMLResponse(calendar_out.page(token), headers=headers)


@app.get("/done-log")
def finished(response: Response, weeks: int = 8, x_done_key: Optional[str] = Header(None)):
    """What the user finished, as weekly notes for Obsidian."""
    if not same_secret(x_done_key, done_log.key()):
        raise HTTPException(status_code=401, detail="Invalid key")
    user_id = user_service.get_user_id(next(iter(ALLOWED_CHAT_IDS))) if len(ALLOWED_CHAT_IDS) == 1 else None
    if not user_id:
        raise HTTPException(status_code=404, detail="Not found")
    response.headers["Cache-Control"] = "private, no-store"
    return {"weeks": done_log.notes(user_id, weeks)}


@app.api_route("/cron/tick", methods=["GET", "POST"])
def cron_tick(background_tasks: BackgroundTasks, x_cron_secret: Optional[str] = Header(None)):
    """Called every 10 minutes by an external cron service, as a second route to the keep-alive loop."""
    global _last_cron_at
    if not CRON_SECRET:
        raise HTTPException(status_code=503, detail="Cron disabled: CRON_SECRET not configured")
    if not same_secret(x_cron_secret, CRON_SECRET):
        logger.warning(f"Cron call refused, header {'missing' if x_cron_secret is None else 'wrong'}")
        raise HTTPException(status_code=401, detail="Invalid cron secret")
    _last_cron_at = now_local()
    background_tasks.add_task(delivery.tick, True)
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), limit_concurrency=MAX_CONNECTIONS,
                timeout_graceful_shutdown=5)
