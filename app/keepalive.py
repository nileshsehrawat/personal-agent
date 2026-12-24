"""Keeps the free Render server awake during the day, and checks for due reminders.

Render stops a free server after 15 minutes without outside requests, and while it is asleep
Render can answer Telegram and the cron service with 429 instead of waking it. So once awake,
the server requests its own public address every 10 minutes. Outside active hours it lets
itself sleep, which keeps the monthly free hours for other services."""
import logging
import threading
from datetime import datetime

import requests

from app import scheduler
from app.config import ACTIVE_FROM_HOUR, PUBLIC_URL, now_local

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 600


def is_active(now: datetime) -> bool:
    return now.hour >= ACTIVE_FROM_HOUR


def beat() -> None:
    """One round: catch up on due messages, then make a request that counts as traffic."""
    scheduler.tick()
    if PUBLIC_URL and is_active(now_local()):
        try:
            code = requests.get(PUBLIC_URL, timeout=30).status_code
            if code != 200:
                logger.warning(f"Keep-alive request returned {code}")
        except requests.RequestException as e:
            logger.warning(f"Keep-alive request failed: {e}")


def _run(stop: threading.Event) -> None:
    while True:
        try:
            beat()
        except Exception:
            logger.exception("Keep-alive round failed")
        if stop.wait(INTERVAL_SECONDS):
            return


def start() -> threading.Event:
    """Starts the loop. Set the returned event to stop it."""
    stop = threading.Event()
    threading.Thread(target=_run, args=(stop,), daemon=True, name="keepalive").start()
    return stop
