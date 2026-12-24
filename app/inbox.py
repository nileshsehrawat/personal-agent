"""Telegram updates, stored before they are acknowledged and handled one at a time.

store() runs inside the webhook. Two workers, one for messages and one for button taps, take
updates in order; taps have their own so they don't wait for a slow AI reply. A third updates the
chat summary. An update Telegram delivers twice is stored once. After a restart, an interrupted tap
runs again. An interrupted message does not, because half of it may be done: if its answer was
finished, that is sent, otherwise the user is told."""
import logging
import queue
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List

from psycopg2.extras import Json

from app import handlers
from app.config import now_local
from app.db_service import tx
from app.logs import log_failure

logger = logging.getLogger(__name__)

STUCK_AFTER = timedelta(minutes=5)
RETRY_SECONDS = 5
REPLY_MAX_AGE = timedelta(hours=2)  # after that, "today" and the times in an answer may be wrong
TAP_REPLAY = timedelta(minutes=15)  # after that, the user has seen it didn't work

_stopping = threading.Event()
_in_progress = set()  # update IDs this process is handling, which are slow at worst, not interrupted

_unclosed = set()  # handled, but the database was away; recover() closes them

_wake = {"message": threading.Event(), "tap": threading.Event()}
_answered: queue.SimpleQueue = queue.SimpleQueue()  # messages whose chat may be due for a summary, None to stop


def _on_message(payload: Dict[str, Any]) -> bool:
    return handlers.on_message(payload, save=lambda replies: _keep_reply(payload["update_id"], replies))


_handle: Dict[str, Callable[[Dict[str, Any]], Any]] = {"message": _on_message, "tap": handlers.on_tap}


def store(update_id: int, kind: str, payload: Dict[str, Any]) -> None:
    with tx() as cur:
        cur.execute(
            "INSERT INTO inbox (update_id, kind, payload, received_at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (update_id, kind, Json(payload), now_local()),
        )
    _wake[kind].set()


def _take(kind: str):
    with tx() as cur:
        cur.execute(
            """UPDATE inbox SET started_at = %s WHERE update_id = (
                   SELECT update_id FROM inbox WHERE kind = %s AND started_at IS NULL
                   ORDER BY update_id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING update_id, payload""",
            (now_local(), kind),
        )
        return cur.fetchone()


def _finish(update_id: int) -> None:
    with tx() as cur:
        # The text isn't needed any more; the row stays a while to recognise a repeat
        cur.execute("UPDATE inbox SET done_at = %s, payload = NULL, reply = NULL WHERE update_id = %s", (now_local(), update_id))


def _keep_reply(update_id: int, replies: List[Dict[str, Any]]) -> None:
    try:
        with tx() as cur:
            cur.execute("UPDATE inbox SET reply = %s WHERE update_id = %s", (Json(replies), update_id))
    except Exception as e:  # sending it matters more
        log_failure(logger, f"Answer to update {update_id} not stored", e)


def _close(update_id: int) -> None:
    """Marks it handled. Tried a few times, or a short database outage would make it look interrupted later."""
    for wait in (1, 3, 0):
        try:
            _finish(update_id)
            _in_progress.discard(update_id)
            return
        except Exception as e:  # stays in _in_progress, so this process won't call it interrupted
            log_failure(logger, f"Update {update_id} not closed", e)
            time.sleep(wait)
    _unclosed.add(update_id)


def work_through(kind: str) -> int:
    """Handles everything waiting, oldest first. The chat is only summarised once nobody is waiting for a reply."""
    count, last = 0, None
    while not _stopping.is_set():
        update = _take(kind)
        if not update:
            break
        _in_progress.add(update["update_id"])
        delivered = None
        try:
            delivered = _handle[kind]({**update["payload"], "update_id": update["update_id"]})
        except Exception as e:
            log_failure(logger, f"Update {update['update_id']} failed", e)
        if delivered is False:
            _in_progress.discard(update["update_id"])  # stays open, recover() sends the rest
        else:
            _close(update["update_id"])
        count, last = count + 1, update["payload"]
    if last and kind == "message" and not _stopping.is_set():
        _answered.put(last)
    return count


def recover() -> None:
    """Deals with updates that a restart interrupted, and wakes the workers for any still waiting."""
    now = now_local()
    for update_id in list(_unclosed):
        _finish(update_id)
        _unclosed.discard(update_id)
        _in_progress.discard(update_id)
    with tx() as cur:
        cur.execute(
            "UPDATE inbox SET started_at = NULL WHERE kind = 'tap' AND done_at IS NULL AND started_at < %s AND received_at > %s AND NOT update_id = ANY(%s)",
            (now - STUCK_AFTER, now - TAP_REPLAY, list(_in_progress)),
        )
        # started_at moves on, so another process doesn't take the same ones
        cur.execute("UPDATE inbox SET started_at = %s WHERE done_at IS NULL AND started_at < %s AND NOT update_id = ANY(%s) RETURNING *",
                    (now, now - STUCK_AFTER, list(_in_progress)))
        interrupted = sorted(cur.fetchall(), key=lambda row: row["update_id"])
    wake()
    for row in interrupted:
        if row["kind"] == "message" and not _tell(row, now):
            break  # Telegram can't be reached; a later round tries again
        _finish(row["update_id"])


def _tell(row: Dict[str, Any], now: datetime) -> bool:
    """Sends the finished answer, or says that there is none. True once the user has it."""
    if not row["reply"] or row["received_at"] < now - REPLY_MAX_AGE:
        return handlers.on_interrupted(row["payload"])
    left = handlers.send_replies(row["payload"]["chat_id"], row["reply"])
    if left:
        _keep_reply(row["update_id"], left)
    return not left


def _summarise() -> None:
    """Its own thread, so a slow summary holds up no message, and the only one, so two never overlap."""
    while (message := _answered.get()) is not None and not _stopping.is_set():
        try:
            handlers.after_message(message)
        except Exception as e:
            log_failure(logger, "Summary failed", e)


def _run(kind: str, stop: threading.Event) -> None:
    while not stop.is_set():
        _wake[kind].wait()
        _wake[kind].clear()
        try:
            work_through(kind)
        except Exception as e:  # the database is unreachable
            log_failure(logger, f"Inbox worker '{kind}' failed", e)
            stop.wait(RETRY_SECONDS)
            _wake[kind].set()


def start(stop: threading.Event) -> List[threading.Thread]:
    global _answered
    _stopping.clear()
    _answered = queue.SimpleQueue()
    threads = [threading.Thread(target=_run, args=(kind, stop), daemon=True, name=f"inbox-{kind}") for kind in _wake]
    threads.append(threading.Thread(target=_summarise, daemon=True, name="inbox-summary"))
    for t in threads:
        t.start()
    return threads


def finish_up() -> None:
    """The server is stopping: finish the current update and leave the rest stored for the next start."""
    _stopping.set()
    _answered.put(None)
    wake()


def wake() -> None:
    for event in _wake.values():
        event.set()
