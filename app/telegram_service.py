import logging
from typing import Any, Dict, List, Optional

import requests
from app.config import TELEGRAM_TOKEN

logger = logging.getLogger(__name__)

API_URL = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
MAX_LEN = 4096  # Telegram's limit per message


def _post(method, payload):
    try:
        return requests.post(f"{API_URL}/{method}", json=payload, timeout=15)
    except requests.RequestException as e:
        logger.error(f"Telegram {method} failed: {e}")
        return None


def send_message(chat_id, text, reply_markup: Optional[Dict[str, Any]] = None):
    """Sends text as Markdown, split to fit Telegram's limit. Falls back to plain text if Markdown fails to parse.
    reply_markup (buttons) goes on the last chunk."""
    # Models write **bold**; Telegram's legacy Markdown uses *bold*
    text = (text or "(empty response)").replace("**", "*")
    chunks = [text[i:i + MAX_LEN] for i in range(0, len(text), MAX_LEN)]
    for n, chunk in enumerate(chunks):
        payload = {"chat_id": chat_id, "text": chunk, "parse_mode": "Markdown"}
        if reply_markup and n == len(chunks) - 1:
            payload["reply_markup"] = reply_markup
        resp = _post("sendMessage", payload)
        if resp is not None and resp.status_code == 400:
            # Unbalanced * or _ breaks Markdown parsing; resend as plain text
            payload.pop("parse_mode")
            resp = _post("sendMessage", payload)
        if resp is not None and not resp.ok:
            logger.error(f"sendMessage error {resp.status_code}: {resp.text}")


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


def todo_keyboard(todos: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """One row per todo: Done, +1h, Tomorrow. callback_data is 't:<action>:<id>' (max 64 bytes)."""
    if not todos:
        return None
    rows = []
    for t in todos:
        title = t["title"] if len(t["title"]) <= 22 else t["title"][:21] + "…"
        rows.append([
            {"text": f"✓ {title}", "callback_data": f"t:d:{t['id']}"},
            {"text": "+1h", "callback_data": f"t:h:{t['id']}"},
            {"text": "Tomorrow", "callback_data": f"t:t:{t['id']}"},
        ])
    return {"inline_keyboard": rows}
