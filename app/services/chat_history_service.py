"""Recent messages, and the running summary of what came before them."""
import re
from typing import Any, Dict, Optional

from app.db_service import tx
from app.formatting import words as split_words


FORWARDED = "[Forwarded from someone else]"  # starts a message that isn't the user's own words


def add_chat_message(user_id: int, role: str, content: str) -> None:
    """role is 'user' or 'assistant'."""
    if not content:
        return
    with tx() as cur:
        cur.execute("INSERT INTO chat_history (user_id, role, content) VALUES (%s, %s, %s)", (user_id, role, content))


def get_context(user_id: int, limit: int) -> Dict[str, Any]:
    """
    What the agent needs to pick up the conversation: the last messages in order, the running
    summary of what came before, and hours since the user last wrote (None if never).
    """
    with tx() as cur:
        cur.execute("SELECT role, content FROM chat_history WHERE user_id = %s ORDER BY id DESC LIMIT %s", (user_id, limit))
        messages = [dict(r) for r in reversed(cur.fetchall())]
        cur.execute(
            """SELECT u.chat_summary,
                      (SELECT EXTRACT(EPOCH FROM LOCALTIMESTAMP - max(created_at)) / 3600
                       FROM chat_history WHERE user_id = u.id AND role = 'user') AS hours
               FROM users u WHERE u.id = %s""",
            (user_id,),
        )
        row = cur.fetchone() or {"chat_summary": None, "hours": None}
    return {"messages": messages, "summary": row["chat_summary"],
            "hours_since": float(row["hours"]) if row["hours"] is not None else None}


def get_undigested(user_id: int, limit: int) -> Dict[str, Any]:
    """The summary so far and the oldest messages it does not cover."""
    with tx() as cur:
        cur.execute("SELECT chat_summary AS summary, digested_id FROM users WHERE id = %s", (user_id,))
        state = dict(cur.fetchone())
        cur.execute(
            "SELECT id, role, content FROM chat_history WHERE user_id = %s AND id > %s ORDER BY id LIMIT %s",
            (user_id, state["digested_id"], limit),
        )
        state["messages"] = cur.fetchall()
    return state


def save_digest(user_id: int, summary: Optional[str], from_id: int, to_id: int) -> bool:
    """False if the chat was cleared or digested by another run since from_id was read."""
    with tx() as cur:
        cur.execute(
            "UPDATE users SET chat_summary = %s, digested_id = %s WHERE id = %s AND digested_id = %s",
            (summary, to_id, user_id, from_id),
        )
        return cur.rowcount > 0


def clear_chat_history(user_id: int) -> None:
    """Clears the messages and their summary. Saved memories stay."""
    with tx() as cur:
        # Moving digested_id on makes a digest that is still running discard its result
        cur.execute(
            """UPDATE users u SET chat_summary = NULL, digested_id =
                   GREATEST(digested_id, (SELECT max(id) FROM chat_history c WHERE c.user_id = u.id))
               WHERE id = %s""",
            (user_id,),
        )
        cur.execute("DELETE FROM chat_history WHERE user_id = %s", (user_id,))


def forget(user_id: int, fact: str) -> None:
    """Removes messages and summary sentences that say most of a deleted fact, so it can't be learned again."""
    words = _words(fact)

    def says_it(text: str) -> bool:
        shared = len(words & _words(text))
        return shared >= min(2, max(1, len(words))) and shared >= 0.6 * len(words)
    with tx() as cur:
        cur.execute("SELECT id, content FROM chat_history WHERE user_id = %s", (user_id,))
        cur.execute("DELETE FROM chat_history WHERE id = ANY(%s)", ([r["id"] for r in cur.fetchall() if says_it(r["content"])],))
        cur.execute("SELECT chat_summary FROM users WHERE id = %s FOR UPDATE", (user_id,))
        summary = cur.fetchone()["chat_summary"]
        if summary:
            kept = " ".join(s for s in re.split(r"(?<=[.!?])\s+", summary) if not says_it(s))
            cur.execute("UPDATE users SET chat_summary = %s WHERE id = %s", (kept or None, user_id))
        # A summary being written now has read the fact. Moving digested_id makes save_digest() discard it
        cur.execute("UPDATE users SET digested_id = digested_id - 1 WHERE id = %s", (user_id,))


def _words(text: str) -> set:
    """'Works at Acme' and 'I work at Acme' share 'work' and 'acme'."""
    return {re.sub(r"s$", "", w) for w in split_words(text)
            if len(w) > 2 and w not in ("has", "the", "and", "user", "named", "with", "for", "have")}
