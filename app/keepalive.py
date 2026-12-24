"""Keeps the free Render server awake while it is needed, and runs the regular delivery round.

Render stops a free server after 15 minutes without outside requests, and while it is asleep
Render can answer Telegram and the cron service with 429 instead of waking it. So once awake,
the server requests its own public address every 10 minutes. At night it lets itself sleep,
unless something is due before morning, which keeps the free hours for other services."""
import logging
import threading
from datetime import datetime, timedelta

import requests

from app import delivery, inbox
from app.config import ACTIVE_FROM_HOUR, PUBLIC_URL, now_local
from app.logs import log_failure
from app.services import schedule_service, todo_service

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 600


def is_needed(now: datetime) -> bool:
    if now.hour >= ACTIVE_FROM_HOUR:
        return True
    morning = now.replace(hour=ACTIVE_FROM_HOUR, minute=0, second=0, microsecond=0)
    reminder, schedule = todo_service.next_due_at(), schedule_service.next_due_at()
    # The morning wake-up can come late, so an exact reminder in the first hour is worth staying up for.
    # An 08:30 brief is not: it repeats, and would use a whole night of free hours every day.
    return bool(reminder and reminder < morning + timedelta(hours=1)) or bool(schedule and schedule < morning)


def beat() -> None:
    """One round. Each step runs even if another fails."""
    for step in (_ping, inbox.recover, lambda: delivery.tick(regular=True)):  # the ping first, a tick can be slow
        try:
            step()
        except Exception as e:
            log_failure(logger, "Keep-alive step failed", e)


def _ping() -> None:
    if PUBLIC_URL and is_needed(now_local()):
        code = requests.get(PUBLIC_URL, timeout=30).status_code
        if code != 200:
            logger.warning(f"Keep-alive request returned {code}")


def _run(stop: threading.Event) -> None:
    while True:
        beat()
        if stop.wait(INTERVAL_SECONDS):
            return


def start(stop: threading.Event) -> None:
    threading.Thread(target=_run, args=(stop,), daemon=True, name="keepalive").start()
