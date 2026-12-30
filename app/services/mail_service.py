"""Mails the user may need to know about: what is stored, and what their answers teach. app/mail.py brings them in.

Only the sender, subject and a one-line gist (for security mails their first words) are kept, for a limited time. Senders write all of it, so it is never given to the
chat model. Only a subject the user puts on their list with a tap gets there."""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from psycopg2.extras import execute_values

from app.config import now_local
from app.db_service import tx
from app.services import schedule_service, todo_service

LEVELS = ("urgent", "important", "unsure", "skip")
WAITING = timedelta(days=7)      # how long a mail without an answer keeps coming up
SKIPPED_FOR = timedelta(days=3)  # how far back /mail skipped goes
LEARNING = timedelta(days=7)     # at first, the message also names what was skipped
KEEP, KEEP_ANSWERED = timedelta(days=14), timedelta(days=60)
IGNORES_TO_MUTE = 2
MAX_EXAMPLES = 12
MORNING_MAIL = {"name": "Morning mail", "time_of_day": "08:55", "days": "daily",
                "instruction": "Check my email and show me what is important.", "ask": "mail"}


# --- mailboxes ---------------------------------------------------------------------

def connect(user_id: int, names: List[str]) -> None:
    """Makes the user's mailboxes exactly these. The first one also adds the morning check, which the user can move, pause or delete."""
    with tx() as cur:
        cur.execute("DELETE FROM mails WHERE NOT (user_id = %s AND account = ANY(%s))", (user_id, names))
        cur.execute("DELETE FROM mail_accounts WHERE NOT (user_id = %s AND name = ANY(%s))", (user_id, names))
        cur.execute("SELECT count(*) AS n FROM mail_accounts")
        first = not cur.fetchone()["n"]
        for name in names:
            cur.execute("INSERT INTO mail_accounts (user_id, name, added_at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (user_id, name, now_local()))
    if first and names and not any(s["ask"] == "mail" for s in schedule_service.list_schedules(user_id)):
        schedule_service.add_schedule(user_id, **MORNING_MAIL)


def accounts(user_id: int) -> List[Dict[str, Any]]:
    with tx() as cur:
        cur.execute("SELECT * FROM mail_accounts WHERE user_id = %s ORDER BY name", (user_id,))
        return cur.fetchall()


def is_connected(user_id: int) -> bool:
    return bool(accounts(user_id))


def is_learning(user_id: int) -> bool:
    return any(now_local() - a["added_at"] < LEARNING for a in accounts(user_id))


# --- mails -------------------------------------------------------------------------

def unknown(user_id: int, account: str, ids: List[str]) -> set:
    """Which of these Gmail IDs are new."""
    with tx() as cur:
        cur.execute("SELECT message_id FROM mails WHERE user_id = %s AND account = %s AND message_id = ANY(%s)", (user_id, account, ids))
        return set(ids) - {r["message_id"] for r in cur.fetchall()}


def save(user_id: int, mails: List[Dict[str, Any]], read_up_to: Dict[str, datetime]) -> None:
    """Sorted mails, and how far each mailbox has been read. Together, so a crash loses neither."""
    with tx() as cur:
        if mails:
            execute_values(
                cur, """INSERT INTO mails (user_id, account, message_id, icloud, sender, address, subject, gist, level, suspicious, received_at) VALUES %s
                        ON CONFLICT (user_id, account, message_id) DO NOTHING""",
                [(user_id, m["account"], m["message_id"], m["icloud"], m["sender"], m["address"], m["subject"], m["gist"], m["level"],
                  m["suspicious"], m["received_at"]) for m in mails])
        for name, moment in read_up_to.items():
            cur.execute("UPDATE mail_accounts SET read_up_to = %s WHERE user_id = %s AND name = %s", (moment, user_id, name))


def to_show(user_id: int, again: bool) -> List[Dict[str, Any]]:
    """What needs the user and has no answer yet: the ones not shown so far, and with again also the last week's."""
    with tx() as cur:
        cur.execute(
            """SELECT * FROM mails WHERE user_id = %s AND level <> 'skip' AND answer IS NULL AND (shown_at IS NULL OR %s AND received_at > %s)
               ORDER BY shown_at IS NOT NULL, array_position(ARRAY['urgent', 'important', 'unsure'], level), received_at DESC, id""",
            (user_id, again, now_local() - WAITING))
        return cur.fetchall()


def still_waiting(user_id: int) -> List[Dict[str, Any]]:
    """Shown in the last week, and no answer yet."""
    with tx() as cur:
        cur.execute("""SELECT DISTINCT ON (account, address, subject) * FROM mails
                       WHERE user_id = %s AND level <> 'skip' AND answer IS NULL AND shown_at IS NOT NULL AND received_at > %s
                       ORDER BY account, address, subject, received_at DESC""", (user_id, now_local() - WAITING))
        return cur.fetchall()


def not_reported(user_id: int) -> List[Dict[str, Any]]:
    """Skipped since the last message."""
    with tx() as cur:
        cur.execute("SELECT * FROM mails WHERE user_id = %s AND level = 'skip' AND shown_at IS NULL ORDER BY received_at DESC", (user_id,))
        return cur.fetchall()


def skipped(user_id: int, limit: int) -> List[Dict[str, Any]]:
    with tx() as cur:
        cur.execute("""SELECT * FROM mails WHERE user_id = %s AND level = 'skip' AND answer IS NULL AND received_at > %s
                       ORDER BY received_at DESC, id LIMIT %s""", (user_id, now_local() - SKIPPED_FOR, limit))
        return cur.fetchall()


def mark_shown(user_id: int, ids: List[int]) -> None:
    with tx() as cur:
        cur.execute("UPDATE mails SET shown_at = %s WHERE user_id = %s AND id = ANY(%s) AND shown_at IS NULL", (now_local(), user_id, ids))


# --- the user's answers ----------------------------------------------------------------

def _get(cur, user_id: int, mail_id: int) -> Optional[Dict[str, Any]]:
    cur.execute("SELECT * FROM mails WHERE id = %s AND user_id = %s FOR UPDATE", (mail_id, user_id))
    return cur.fetchone()


def _answer(cur, mail: Dict[str, Any], answer: str) -> None:
    cur.execute("UPDATE mails SET answer = %s, answered_at = %s WHERE id = %s", (answer, now_local(), mail["id"]))
    # Repeats of it were shown as one, so they are answered with it. Only as seen: one tap must not count as several ignores
    cur.execute("""UPDATE mails SET answer = 'seen', answered_at = %s WHERE user_id = %s AND account = %s AND address = %s AND subject = %s
                   AND answer IS NULL AND shown_at IS NOT NULL AND level <> 'skip'""",
                (now_local(), mail["user_id"], mail["account"], mail["address"], mail["subject"]))


def _set_rule(cur, user_id: int, address: str, rule: str) -> None:
    cur.execute("""INSERT INTO mail_senders (user_id, address, rule) VALUES (%s, %s, %s)
                   ON CONFLICT (user_id, address) DO UPDATE SET rule = EXCLUDED.rule""", (user_id, address, rule))


def make_todo(user_id: int, mail_id: int) -> str:
    with tx() as cur:
        mail = _get(cur, user_id, mail_id)
        if not mail:
            return "That mail is no longer stored"
        if mail["answer"] == "todo":
            return "Already on your list"
        _answer(cur, mail, "todo")
    todo = todo_service.add_todo(user_id, f"Mail: {mail['subject']}"[:200], notes=f"From {mail['sender']} ({mail['address']}), {mail['account']}")
    return "Already on your list" if todo.get("existing") else "Added to your todos"


def ignore(user_id: int, mail_id: int) -> str:
    """The sorting learns from it, and the second one from the same sender mutes that sender."""
    with tx() as cur:
        mail = _get(cur, user_id, mail_id)
        if not mail:
            return "That mail is no longer stored"
        _answer(cur, mail, "ignore")
        cur.execute("SELECT count(*) AS n FROM mails WHERE user_id = %s AND address = %s AND answer = 'ignore'", (user_id, mail["address"]))
        if cur.fetchone()["n"] < IGNORES_TO_MUTE:
            return "Okay, less like this"
        _set_rule(cur, user_id, mail["address"], "never")
    return f"Muted {mail['sender']}. /mail senders brings it back"


def seen(user_id: int, mail_ids: List[int]) -> str:
    """Takes them off the list. Says nothing about the sender."""
    with tx() as cur:
        for mail_id in mail_ids:
            mail = _get(cur, user_id, mail_id)
            if mail and not mail["answer"]:
                _answer(cur, mail, "seen")
    return "Cleared"


def always(user_id: int, mail_id: int) -> str:
    with tx() as cur:
        mail = _get(cur, user_id, mail_id)
        if not mail:
            return "That mail is no longer stored"
        _answer(cur, mail, "missed" if mail["level"] == "skip" else "always")
        _set_rule(cur, user_id, mail["address"], "always")
        # Old ignores must not mute the sender again at the next one
        cur.execute("UPDATE mails SET answer = NULL WHERE user_id = %s AND address = %s AND answer = 'ignore' AND id <> %s", (user_id, mail["address"], mail_id))
    return f"Always showing {mail['sender']} from now on"


def rules(user_id: int) -> Dict[str, str]:
    with tx() as cur:
        cur.execute("SELECT address, rule FROM mail_senders WHERE user_id = %s", (user_id,))
        return {r["address"]: r["rule"] for r in cur.fetchall()}


def list_rules(user_id: int) -> List[Dict[str, Any]]:
    with tx() as cur:
        cur.execute("SELECT id, address, rule FROM mail_senders WHERE user_id = %s ORDER BY rule, address", (user_id,))
        return cur.fetchall()


def drop_rule(user_id: int, rule_id: int) -> str:
    with tx() as cur:
        cur.execute("DELETE FROM mail_senders WHERE id = %s AND user_id = %s RETURNING address", (rule_id, user_id))
        row = cur.fetchone()
        if not row:
            return "Already removed"
        cur.execute("UPDATE mails SET answer = NULL WHERE user_id = %s AND address = %s AND answer = 'ignore'", (user_id, row["address"]))
    return f"No rule for {row['address']} any more"


def examples(user_id: int) -> List[Dict[str, Any]]:
    """The latest corrections, for the sorting."""
    with tx() as cur:
        cur.execute("""SELECT sender, subject, answer FROM mails WHERE user_id = %s AND answer <> 'seen'
                       ORDER BY answered_at DESC, id DESC LIMIT %s""", (user_id, MAX_EXAMPLES))
        return cur.fetchall()


def stats(user_id: int, days: int = 7) -> Dict[str, int]:
    with tx() as cur:
        cur.execute(
            """SELECT count(*) AS read, count(*) FILTER (WHERE level <> 'skip') AS shown, count(*) FILTER (WHERE answer = 'ignore') AS ignored,
                      count(*) FILTER (WHERE answer = 'missed') AS missed, count(*) FILTER (WHERE answer = 'todo') AS todos
               FROM mails WHERE user_id = %s AND received_at > %s""", (user_id, now_local() - timedelta(days=days)))
        return cur.fetchone()


def cleanup(cur, now: datetime) -> None:
    cur.execute("DELETE FROM mails WHERE received_at < %s OR answer IS NULL AND received_at < %s", (now - KEEP_ANSWERED, now - KEEP))
