from typing import Optional

from app.db_service import tx


def get_or_create_user(telegram_id: int, username: Optional[str]) -> int:
    with tx() as cur:
        cur.execute(
            """INSERT INTO users (telegram_id, username) VALUES (%s, %s)
               ON CONFLICT (telegram_id) DO NOTHING RETURNING id""",
            (telegram_id, username),
        )
        created = cur.fetchone()
        if not created:
            cur.execute("SELECT id FROM users WHERE telegram_id = %s", (telegram_id,))
            return cur.fetchone()["id"]
    from app.services.schedule_service import seed_defaults
    seed_defaults(created["id"])
    return created["id"]


def get_user_id(telegram_id: int) -> Optional[int]:
    with tx() as cur:
        cur.execute("SELECT id FROM users WHERE telegram_id = %s", (telegram_id,))
        row = cur.fetchone()
    return row and row["id"]


def sees_todos_on_iphone(user_id: int) -> bool:
    """Whether a calendar app has fetched them, see app/calendar_out.py."""
    with tx() as cur:
        cur.execute("SELECT calendar_seen_at IS NOT NULL AS seen FROM users WHERE id = %s", (user_id,))
        row = cur.fetchone()
    return bool(row and row["seen"])
