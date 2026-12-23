import logging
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


def send_message(chat_id, text):
    """Sends text as Markdown, split to fit Telegram's limit. Falls back to plain text if Markdown fails to parse."""
    # Models write **bold**; Telegram's legacy Markdown uses *bold*
    text = (text or "(empty response)").replace("**", "*")
    for i in range(0, len(text), MAX_LEN):
        chunk = text[i:i + MAX_LEN]
        resp = _post("sendMessage", {"chat_id": chat_id, "text": chunk, "parse_mode": "Markdown"})
        if resp is not None and resp.status_code == 400:
            # Unbalanced * or _ breaks Markdown parsing; resend as plain text
            resp = _post("sendMessage", {"chat_id": chat_id, "text": chunk})
        if resp is not None and not resp.ok:
            logger.error(f"sendMessage error {resp.status_code}: {resp.text}")


def send_typing(chat_id):
    _post("sendChatAction", {"chat_id": chat_id, "action": "typing"})
