import logging
import time
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import requests

from app.cards import dot
from app.config import TELEGRAM_TOKEN
from app.formatting import plain, split_text, to_html

logger = logging.getLogger(__name__)

_parts_sent: Dict[Tuple[int, str], int] = {}  # long messages that got through only in part, for the next try
MAX_UNFINISHED = 50

API_URL = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"


def _post(method, payload):
    try:
        return requests.post(f"{API_URL}/{method}", json=payload, timeout=15)
    except requests.RequestException as e:
        # Never log the exception itself: it holds the URL, and the URL holds the bot token
        logger.error(f"Telegram {method} failed: {type(e).__name__}")
        return None


def _send_part(payload, plain: str) -> bool:
    """
    One message. Short outages are retried here. True when there is nothing left to do: Telegram has it,
    or refused it for good, for example because the user blocked the bot. False: worth trying again later.
    """
    for wait in (1, 3, 0):
        resp = _post("sendMessage", payload)
        if resp is not None and resp.status_code == 400 and "parse_mode" in payload:
            payload.pop("parse_mode")
            payload["text"] = plain
            if "reply_markup" in payload:
                payload["reply_markup"] = _without_colors(payload["reply_markup"])
            resp = _post("sendMessage", payload)
        if resp is not None and resp.ok:
            return True
        logger.error(f"sendMessage error {resp.status_code if resp is not None else 'no answer'}")
        if resp is not None and resp.status_code in (400, 403):  # not 404, which means the bot token is wrong
            return True
        time.sleep(wait)
    return False


def send_message(chat_id, text, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    """Sends the model's light Markdown as Telegram HTML, split to fit the length limit.
    Falls back to plain text and plain buttons if Telegram rejects the message. Buttons go on the last part.
    False if it should be sent again later. Sending the same text again then goes on from the first part that is missing."""
    parts = split_text(text or "(empty response)")
    done = _parts_sent.pop((chat_id, text), 0)
    for n, part in enumerate(parts):
        if n < done:
            continue
        payload = {"chat_id": chat_id, "text": to_html(part), "parse_mode": "HTML",
                   # A preview would make Telegram open any link in the text without a tap
                   "link_preview_options": {"is_disabled": True}}
        if reply_markup and n == len(parts) - 1:
            payload["reply_markup"] = reply_markup
        if not _send_part(payload, plain(part)):
            if n:
                while len(_parts_sent) >= MAX_UNFINISHED:
                    _parts_sent.pop(next(iter(_parts_sent)), None)
                _parts_sent[(chat_id, text)] = n
            return False
    return True


def send_typing(chat_id):
    _post("sendChatAction", {"chat_id": chat_id, "action": "typing"})


def answer_callback(callback_id: str, text: str = ""):
    """Stops the button's loading spinner and shows a short toast."""
    _post("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})


def edit_buttons(chat_id, message_id: int, reply_markup: Optional[Dict[str, Any]]):
    _post("editMessageReplyMarkup", {
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_markup": reply_markup or {"inline_keyboard": []},
    })


# --- keyboards. callback_data is '<group>:<action>:<id>', at most 64 bytes; handlers.py acts on it ---

def _button(text: str, data: str, style: Optional[str] = None) -> Dict[str, Any]:
    return {"text": text, "callback_data": data, **({"style": style} if style else {})}


def todo_keyboard(todo: Dict[str, Any]) -> Dict[str, Any]:
    """Buttons for one reminder."""
    i = todo["id"]
    if todo["kind"] == "event":  # it happens at its time, so only the reminder can wait
        return {"inline_keyboard": [[_button("Got it", f"t:k:{i}", "success"), _button("Again in 10 min", f"t:h:{i}", "primary")]]}
    return {"inline_keyboard": [[_button("Done", f"t:d:{i}", "success"), _button("+1h", f"t:h:{i}", "primary"),
                                 _button("Another day" if todo["habit_id"] else "Tomorrow", f"t:t:{i}", "primary")]]}


def checklist_keyboard(todos: List[Dict[str, Any]], today: date) -> Optional[Dict[str, Any]]:
    """One button per todo: green once done, red while urgent or overdue. The button says what a tap
    should lead to (done or open), so a repeated tap does no harm. The last one moves what is left."""
    if not todos:
        return None
    rows = []
    label = 60 if len(todos) <= 10 else 30  # Telegram also limits the size of all buttons together
    for t in todos:
        done = t["status"] == "done"
        late = t["due_date"] and t["due_date"] < today
        rows.append([_button(("✓ " if done else f"{dot(t)} ") + t["title"].replace("`", "")[:label],
                             f"c:{'o' if done else 'd'}:{t['id']}",
                             "success" if done else "danger" if t["priority"] == 1 or late else None)])
    if any(is_left_today(t, today) for t in todos):
        rows.append([_button("Move the rest to tomorrow", "c:m:0", "primary")])
    return {"inline_keyboard": rows}


def with_stop(markup: Optional[Dict[str, Any]], schedule_id: int) -> Dict[str, Any]:
    """Under a repeating message, so one that isn't wanted any more takes one tap to end."""
    return {"inline_keyboard": (markup or {}).get("inline_keyboard", []) + [[_button("Stop sending this", f"s:p:{schedule_id}")]]}


def _without_colors(markup: Dict[str, Any]) -> Dict[str, Any]:
    return {"inline_keyboard": [[{k: v for k, v in b.items() if k != "style"} for b in row]
                                for row in markup["inline_keyboard"]]}


def without_rows(markup: Optional[Dict[str, Any]], data: str) -> List[List[Dict[str, Any]]]:
    """The other choices on a message once this one is used. Empty if none of them is left to make."""
    rows = [row for row in (markup or {}).get("inline_keyboard", []) if all(b.get("callback_data") != data for b in row)]
    return rows if any(b.get("callback_data", "")[:4] in ("p:m:", "p:d:") for row in rows for b in row) else []


def is_left_today(todo: Dict[str, Any], today: date) -> bool:
    return todo["status"] in ("todo", "doing") and bool(todo["due_date"]) and todo["due_date"] <= today


def checklist_ids(markup: Optional[Dict[str, Any]]) -> List[int]:
    data = [b.get("callback_data", "") for row in (markup or {}).get("inline_keyboard", []) for b in row]
    return [int(d[4:]) for d in data if d[:4] in ("c:d:", "c:o:", "c:x:")]
