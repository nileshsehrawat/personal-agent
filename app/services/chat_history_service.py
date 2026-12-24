from app.db_service import get_connection
from typing import Any, Dict, Optional

def add_chat_message(user_id: int, role: str, content: str) -> None:
    """
    Persists a chat message (role: 'user' or 'assistant') to the database.
    """
    if not content:
        return
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO chat_history (user_id, role, content) VALUES (%s, %s, %s)",
        (user_id, role, content)
    )
    conn.commit()
    conn.close()

def get_context(user_id: int, limit: int) -> Dict[str, Any]:
    """
    What the agent needs to pick up the conversation: the last messages in order, the running
    summary of what came before, and hours since the user last wrote (None if never).
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT role, content FROM chat_history WHERE user_id = %s ORDER BY id DESC LIMIT %s", (user_id, limit)
    )
    messages = [{"role": r, "content": c} for r, c in reversed(cursor.fetchall())]
    cursor.execute(
        """SELECT u.chat_summary,
                  (SELECT EXTRACT(EPOCH FROM LOCALTIMESTAMP - max(created_at)) / 3600
                   FROM chat_history WHERE user_id = u.id AND role = 'user')
           FROM users u WHERE u.id = %s""",
        (user_id,),
    )
    summary, hours = cursor.fetchone() or (None, None)
    conn.close()
    return {"messages": messages, "summary": summary, "hours_since": float(hours) if hours is not None else None}


def get_undigested(user_id: int, limit: int) -> Dict[str, Any]:
    """The summary so far and the oldest messages it does not cover, as (id, role, content)."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT chat_summary, digested_id FROM users WHERE id = %s", (user_id,))
    summary, digested_id = cursor.fetchone()
    cursor.execute(
        "SELECT id, role, content FROM chat_history WHERE user_id = %s AND id > %s ORDER BY id LIMIT %s",
        (user_id, digested_id, limit),
    )
    rows = cursor.fetchall()
    conn.close()
    return {"summary": summary, "digested_id": digested_id, "messages": rows}


def save_digest(user_id: int, summary: Optional[str], from_id: int, to_id: int) -> bool:
    """False if the chat was cleared or digested by another run since from_id was read."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE users SET chat_summary = %s, digested_id = %s WHERE id = %s AND digested_id = %s",
        (summary, to_id, user_id, from_id),
    )
    ok = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return ok


def clear_chat_history(user_id: int) -> None:
    """Clears the messages and their summary. Saved memories stay."""
    conn = get_connection()
    cursor = conn.cursor()
    # Moving digested_id on makes a digest that is still running discard its result
    cursor.execute(
        """UPDATE users u SET chat_summary = NULL, digested_id =
               GREATEST(digested_id, (SELECT max(id) FROM chat_history c WHERE c.user_id = u.id))
           WHERE id = %s""",
        (user_id,),
    )
    cursor.execute("DELETE FROM chat_history WHERE user_id = %s", (user_id,))
    conn.commit()
    conn.close()
