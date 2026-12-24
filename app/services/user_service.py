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
