import psycopg2
import os
from app.config import DATABASE_URL

# SQLite implementation (Commented out due to ephemeral storage on Render free tier)
# import sqlite3
# DB_PATH = "personal_agent.db"
# def get_connection():
#     return sqlite3.connect(DB_PATH)

def get_connection():
    # Using Postgres (Neon.tech) for persistent storage
    return psycopg2.connect(DATABASE_URL, sslmode='require')

def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # NOTE: Postgres uses SERIAL instead of AUTOINCREMENT for PRIMARY KEY
    
    # Users table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id SERIAL PRIMARY KEY,
        telegram_id BIGINT UNIQUE NOT NULL,
        username TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # Tasks table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS tasks (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT,
        status TEXT DEFAULT 'pending',
        due_date TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Habits table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS habits (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        frequency TEXT DEFAULT 'daily',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Habit Logs table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS habit_logs (
        id SERIAL PRIMARY KEY,
        habit_id INTEGER NOT NULL,
        logged_at DATE DEFAULT CURRENT_DATE,
        FOREIGN KEY (habit_id) REFERENCES habits (id),
        UNIQUE(habit_id, logged_at)
    )
    """)

    # Events table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS events (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        start_time TIMESTAMP,
        end_time TIMESTAMP,
        location TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Memories table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS memories (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        content TEXT NOT NULL,
        importance INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Chat History table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS chat_history (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id)
    )
    """)

    # Todos: replace the old tasks table. Area and project are free text so new ones
    # need no schema change; priority is 1 urgent, 2 high, 3 medium, 4 low.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS todos (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id),
        title TEXT NOT NULL,
        notes TEXT,
        area TEXT NOT NULL DEFAULT 'Personal',
        project TEXT,
        priority SMALLINT NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 4),
        status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'doing', 'done', 'cancelled')),
        due_date DATE,
        due_time TIME,
        reminded_at TIMESTAMP,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        completed_at TIMESTAMP
    )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS todos_user_status ON todos (user_id, status)")

    # Every change to a todo, with the row as it was before. Used for undo.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS todo_events (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id),
        todo_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        before JSONB,
        undone BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # Scheduled messages. The instruction is a prompt the agent runs at that time,
    # so the user can change what a message contains by asking in chat.
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS schedules (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id),
        name TEXT NOT NULL,
        time_of_day TIME NOT NULL,
        days TEXT NOT NULL DEFAULT 'daily',
        instruction TEXT NOT NULL,
        todo_buttons BOOLEAN NOT NULL DEFAULT TRUE,
        enabled BOOLEAN NOT NULL DEFAULT TRUE,
        last_run_on DATE,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """)

    cursor.execute("CREATE TABLE IF NOT EXISTS app_migrations (name TEXT PRIMARY KEY, ran_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()

    _run_migration(conn, "todos_v1_from_tasks", """
        INSERT INTO todos (user_id, title, notes, status, due_date, created_at, updated_at, completed_at)
        SELECT user_id, title, description,
               CASE WHEN status = 'completed' THEN 'done' ELSE 'todo' END,
               due_date::date, created_at, created_at,
               CASE WHEN status = 'completed' THEN created_at END
        FROM tasks
    """)
    # nudge: the friendly line a reminder opens with, written when the todo is saved.
    # todo_title: set on repeating chores, so each run creates a todo with buttons.
    # chat_summary covers chat_history up to digested_id; older messages start out as covered.
    _run_migration(conn, "voice_and_digest_v1", """
        ALTER TABLE todos ADD COLUMN IF NOT EXISTS nudge TEXT;
        ALTER TABLE schedules ADD COLUMN IF NOT EXISTS todo_title TEXT;
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS chat_summary TEXT,
            ADD COLUMN IF NOT EXISTS digested_id INTEGER NOT NULL DEFAULT 0;
        UPDATE users u SET digested_id =
            COALESCE((SELECT max(id) FROM chat_history c WHERE c.user_id = u.id), 0);
    """)
    # checklist: send today's open todos as a tap-to-complete list, without an AI call
    _run_migration(conn, "schedules_checklist_v1",
                   "ALTER TABLE schedules ADD COLUMN IF NOT EXISTS checklist BOOLEAN NOT NULL DEFAULT FALSE")
    _run_migration(conn, "default_schedules_v1", _seed_existing_users)
    _run_migration(conn, "evening_check_v1", _add_evening_check)
    # Events become todos with kind 'event', so there is one list to search and remind from.
    # remind_before is minutes before the due time; tags are free text.
    _run_migration(conn, "todos_v2_events_tags", """
        ALTER TABLE todos
            ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'task' CHECK (kind IN ('task', 'event')),
            ADD COLUMN IF NOT EXISTS tags TEXT[] NOT NULL DEFAULT '{}',
            ADD COLUMN IF NOT EXISTS remind_before INTEGER NOT NULL DEFAULT 30;
        INSERT INTO todos (user_id, title, notes, kind, due_date, due_time, created_at, updated_at)
        SELECT user_id, title,
               NULLIF(concat_ws(E'\\n', 'Location: ' || location, 'Ends: ' || to_char(end_time, 'YYYY-MM-DD HH24:MI')), ''),
               'event', start_time::date, NULLIF(start_time::time, '00:00'), created_at, created_at
        FROM events
    """)

    conn.close()


def _seed_existing_users(cursor):
    from app.services.schedule_service import seed_defaults
    cursor.execute("SELECT id FROM users WHERE id NOT IN (SELECT user_id FROM schedules)")
    for (user_id,) in cursor.fetchall():
        seed_defaults(user_id)


def _add_evening_check(cursor):
    from app.services.schedule_service import EVENING_CHECK, add_schedule
    cursor.execute("SELECT id FROM users WHERE id NOT IN (SELECT user_id FROM schedules WHERE checklist)")
    for (user_id,) in cursor.fetchall():
        add_schedule(user_id, **EVENING_CHECK)


def _run_migration(conn, name, step):
    """Runs step once, recorded by name in app_migrations. step is SQL or a function taking a cursor."""
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM app_migrations WHERE name = %s", (name,))
    if cursor.fetchone():
        return
    if callable(step):
        step(cursor)
    else:
        cursor.execute(step)
    cursor.execute("INSERT INTO app_migrations (name) VALUES (%s)", (name,))
    conn.commit()

if __name__ == "__main__":
    init_db()
    print("PostgreSQL Database initialized successfully.")
