import logging
from datetime import date
from typing import Any, Dict, List, Optional

import requests
from app.cards import dot
from app.config import TELEGRAM_TOKEN
from app.formatting import split_text, to_html

logger = logging.getLogger(__name__)

API_URL = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"


def _post(method, payload):
    try:
        return requests.post(f"{API_URL}/{method}", json=payload, timeout=15)
    except requests.RequestException as e:
        logger.error(f"Telegram {method} failed: {e}")
        return None


def send_message(chat_id, text, reply_markup: Optional[Dict[str, Any]] = None) -> bool:
    """Sends the model's light Markdown as Telegram HTML, split to fit the length limit.
    Falls back to plain text and plain buttons if Telegram rejects the message. Buttons go on the last part.
    Returns False if any part was not delivered."""
    delivered = True
    parts = split_text(text or "(empty response)")
    for n, part in enumerate(parts):
        payload = {"chat_id": chat_id, "text": to_html(part), "parse_mode": "HTML"}
        if reply_markup and n == len(parts) - 1:
            payload["reply_markup"] = reply_markup
        resp = _post("sendMessage", payload)
        if resp is not None and resp.status_code == 400:
            payload.pop("parse_mode")
            payload["text"] = part
            if "reply_markup" in payload:
                payload["reply_markup"] = _without_colors(payload["reply_markup"])
            resp = _post("sendMessage", payload)
        if resp is not None and not resp.ok:
            logger.error(f"sendMessage error {resp.status_code}: {resp.text}")
        delivered = delivered and resp is not None and resp.ok
    return delivered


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


def todo_keyboard(todo: Dict[str, Any]) -> Dict[str, Any]:
    """Buttons for one reminder. callback_data is 't:<action>:<id>'."""
    return {"inline_keyboard": [[
        {"text": "Done", "callback_data": f"t:d:{todo['id']}", "style": "success"},
        {"text": "+1h", "callback_data": f"t:h:{todo['id']}", "style": "primary"},
        {"text": "Tomorrow", "callback_data": f"t:t:{todo['id']}", "style": "primary"},
    ]]}


def checklist_keyboard(todos: List[Dict[str, Any]], today: date) -> Optional[Dict[str, Any]]:
    """One button per todo: green once done, red while urgent or overdue. A tap completes it,
    another tap reopens it. The last button moves what is left."""
    if not todos:
        return None
    rows = []
    for t in todos:
        done = t["status"] == "done"
        button = {"text": ("✓ " if done else f"{dot(t)} ") + t["title"].replace("`", "")[:60], "callback_data": f"c:x:{t['id']}"}
        if done:
            button["style"] = "success"
        elif t["priority"] == 1 or (t["due_date"] and t["due_date"] < today):
            button["style"] = "danger"
        rows.append([button])
    if any(is_left_today(t, today) for t in todos):
        rows.append([{"text": "Move the rest to tomorrow", "callback_data": "c:m:0", "style": "primary"}])
    return {"inline_keyboard": rows}


def _without_colors(markup: Dict[str, Any]) -> Dict[str, Any]:
    return {"inline_keyboard": [[{k: v for k, v in b.items() if k != "style"} for b in row]
                                for row in markup["inline_keyboard"]]}


def is_left_today(todo: Dict[str, Any], today: date) -> bool:
    return todo["status"] in ("todo", "doing") and bool(todo["due_date"]) and todo["due_date"] <= today


def checklist_ids(markup: Optional[Dict[str, Any]]) -> List[int]:
    data = [b.get("callback_data", "") for row in (markup or {}).get("inline_keyboard", []) for b in row]
    return [int(d[4:]) for d in data if d.startswith("c:x:")]
