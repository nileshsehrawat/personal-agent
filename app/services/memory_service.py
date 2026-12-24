"""Lasting facts about the user."""
import re
import unicodedata
from typing import Any, Dict, List, Optional

from app.db_service import tx

MAX_LENGTH = 500
_CREDENTIAL = re.compile(r"passw|passcode|\botp\b|\bpin\b|\bcvv\b|api.?key|\bsecret (?:key|code)|\btoken\b|\d(?:[ -]?\d){12,}", re.I)
_LONG_NUMBER = re.compile(r"\d(?:[ -]?\d){8,}")


def is_secret(text: str, strict: bool = False) -> bool:
    """Credentials and card numbers. strict also covers any long number, such as an account, ID or phone."""
    return bool(_CREDENTIAL.search(text) or (strict and _LONG_NUMBER.search(text)))


def key(fact: str) -> str:
    """Equal for the same fact, whatever its case, spacing and final full stop."""
    return " ".join(unicodedata.normalize("NFC", fact).casefold().split()).rstrip(".!। ")


def add_memory(user_id: int, content: str, importance: Optional[int] = 1) -> int:
    """Its ID, or that of the same fact saved before."""
    content = content.strip()[:MAX_LENGTH]
    with tx() as cur:
        cur.execute("SELECT id, content FROM memories WHERE user_id = %s ORDER BY id", (user_id,))
        same = next((m["id"] for m in cur.fetchall() if key(m["content"]) == key(content)), None)
        if same:
            return same
        cur.execute(
            "INSERT INTO memories (user_id, content, importance) VALUES (%s, %s, %s) RETURNING id",
            (user_id, content, min(5, max(1, importance or 1))),
        )
        return cur.fetchone()["id"]


def list_memories(user_id: int, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Most important first, then newest."""
    with tx() as cur:
        cur.execute(
            """SELECT id, content, importance, created_at FROM memories WHERE user_id = %s
               ORDER BY importance DESC, created_at DESC LIMIT %s""",
            (user_id, limit),
        )
        return cur.fetchall()


def delete_memory(user_id: int, memory_id: int) -> Optional[str]:
    """Returns the deleted text, or None if there was no such memory."""
    with tx() as cur:
        cur.execute("DELETE FROM memories WHERE id = %s AND user_id = %s RETURNING content", (memory_id, user_id))
        row = cur.fetchone()
    return row and row["content"]
