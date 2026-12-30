"""Postgres access. Services open one transaction with tx(); init_db() creates and migrates the schema."""
import threading
import time
from contextlib import contextmanager

import certifi
import psycopg2
from psycopg2.extensions import TRANSACTION_STATUS_IDLE, TRANSACTION_STATUS_INERROR, TRANSACTION_STATUS_INTRANS
from psycopg2.extras import RealDictCursor

from app.config import DATABASE_URL, DB_SSLMODE


def get_connection():
    """A new connection, for the caller to close. Everything but the migrations goes through tx()."""
    # A connection that goes silent fails within about 30 seconds, instead of holding up reminders
    kwargs = {"sslmode": DB_SSLMODE, "connect_timeout": 10, "keepalives_idle": 10, "keepalives_interval": 5,
              "keepalives_count": 3, "tcp_user_timeout": 30000}
    if DB_SSLMODE.startswith("verify"):
        kwargs["sslrootcert"] = certifi.where()
    return psycopg2.connect(DATABASE_URL, **kwargs)


# Opening a connection takes several round trips to Neon, so tx() keeps a few for the next transaction.
# An idle one doesn't stop Neon from sleeping. Reused ones rely on nothing being set for the whole session:
# no SET without LOCAL, no session advisory locks, no temporary tables.
MAX_IDLE = 4
IDLE_SECONDS = 60  # Neon closes them when it sleeps, which is after minutes
MAX_OPEN = 20  # threads in a transaction at once. Neon allows about 100, and a deploy runs two copies

_idle = []  # (connection, its DATABASE_URL, when it was returned), latest last
_idle_lock = threading.Lock()
_slots = threading.BoundedSemaphore(MAX_OPEN)
_thread = threading.local()


@contextmanager
def tx():
    """One transaction, with dict rows: commits at the end, rolls back on an error."""
    nested = getattr(_thread, "in_tx", False)
    if not nested:  # a thread that already holds a connection never waits, or all of them could wait for each other
        _slots.acquire()
        _thread.in_tx = True
    try:
        conn = _begin()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                yield cursor
            _run(conn, "COMMIT")
        finally:
            _give_back(conn)
    finally:
        if not nested:
            _thread.in_tx = False
            _slots.release()


def _run(conn, command):
    with conn.cursor() as cursor:
        cursor.execute(command)


def _begin():
    """A connection with a transaction open. BEGIN also shows whether a kept one still works: if it fails,
    nothing has run yet, so it is safe to go on with another. Nothing after BEGIN is ever repeated."""
    while True:
        with _idle_lock:
            conn, url, since = _idle.pop() if _idle else (None, None, 0)
        if not conn:
            break
        if url == DATABASE_URL and time.monotonic() - since < IDLE_SECONDS:
            try:
                _run(conn, "BEGIN")
                return conn
            except psycopg2.Error:
                pass
        conn.close()
        close_idle()  # the others are older, or were probably cut off together with it
    conn = get_connection()
    conn.autocommit = True  # psycopg2 sends no BEGIN of its own; tx() does
    _run(conn, "BEGIN")
    return conn


def _give_back(conn):
    """Keeps the connection only if it is known to be outside a transaction. Closes it otherwise."""
    try:
        if conn.info.transaction_status in (TRANSACTION_STATUS_INTRANS, TRANSACTION_STATUS_INERROR):
            _run(conn, "ROLLBACK")
    except psycopg2.Error:
        pass  # broken, so its status is no longer idle
    if conn.info.transaction_status == TRANSACTION_STATUS_IDLE:
        with _idle_lock:
            if len(_idle) < MAX_IDLE:
                _idle.append((conn, DATABASE_URL, time.monotonic()))
                return
    conn.close()


def close_idle():
    """Closes the kept connections. Ones in use are not touched."""
    with _idle_lock:
        conns = [conn for conn, _, _ in _idle]
        _idle.clear()
    for conn in conns:
        conn.close()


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
    _run_migration(conn, "reliable_delivery_v1", _reliable_delivery)
    _run_migration(conn, "planning_v1", PLANNING_SQL)
    # ask: 'day' or 'week', a question from app/checkin.py instead of an instruction for the agent
    _run_migration(conn, "schedules_ask_v1", "ALTER TABLE schedules ADD COLUMN IF NOT EXISTS ask TEXT CHECK (ask IN ('day', 'week'))")
    _run_migration(conn, "default_schedules_v1", _seed_existing_users)
    _run_migration(conn, "evening_check_v1", _add_evening_check)
    _run_migration(conn, "ask_instead_of_brief_v1", _ask_instead_of_brief)
    _run_migration(conn, "calendar_v1", CALENDAR_SQL)
    _run_migration(conn, "mail_v1", MAIL_SQL)
    _run_migration(conn, "mail_seen_v1", """
        ALTER TABLE mails DROP CONSTRAINT IF EXISTS mails_answer_check;
        ALTER TABLE mails ADD CONSTRAINT mails_answer_check CHECK (answer IN ('todo', 'ignore', 'always', 'missed', 'seen'));
    """)
    # calendar_token: the secret part of the address the iPhone reads todos from, see app/calendar_out.py
    _run_migration(conn, "calendar_out_v1", """
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS calendar_token TEXT UNIQUE,
            ADD COLUMN IF NOT EXISTS calendar_seen_at TIMESTAMP""")
    # A one-off from the first day of testing that was saved as a daily message
    _run_migration(conn, "drop_test_reminder_v1", "DELETE FROM schedules WHERE lower(name) = 'bot test reminder' AND todo_title IS NULL")
    conn.close()


# inbox: every Telegram update, stored before it is acknowledged, so a restart can't lose one
# and a repeated delivery can't run twice. reply: the finished answer, until Telegram has all of it.
# remind_at / next_run_at: the moment something is due. claimed_until: a short lease while it is
# being sent, so nothing is marked as sent before Telegram has it.
# todo_events.batch groups everything one message or tap changed, so undo reverts all of it.
DELIVERY_SQL = """
    CREATE TABLE IF NOT EXISTS inbox (
        update_id BIGINT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('message', 'tap')),
        payload JSONB,
        reply JSONB,
        received_at TIMESTAMP NOT NULL,
        started_at TIMESTAMP,
        done_at TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS inbox_open ON inbox (kind, update_id) WHERE done_at IS NULL;
    ALTER TABLE todos
        ADD COLUMN IF NOT EXISTS remind_at TIMESTAMP,
        ADD COLUMN IF NOT EXISTS claimed_until TIMESTAMP;
    UPDATE todos SET remind_at = due_date + due_time - remind_before * interval '1 minute'
        WHERE due_date IS NOT NULL AND due_time IS NOT NULL;
    ALTER TABLE schedules
        ADD COLUMN IF NOT EXISTS next_run_at TIMESTAMP,
        ADD COLUMN IF NOT EXISTS claimed_until TIMESTAMP;
    ALTER TABLE todo_events
        ADD COLUMN IF NOT EXISTS batch TEXT,
        ADD COLUMN IF NOT EXISTS actor TEXT NOT NULL DEFAULT 'user',
        ADD COLUMN IF NOT EXISTS changed TEXT[];
    CREATE INDEX IF NOT EXISTS todo_events_user ON todo_events (user_id, id);
    CREATE INDEX IF NOT EXISTS chat_history_user ON chat_history (user_id, id);
"""


def _reliable_delivery(cursor):
    from app.config import now_local
    from app.services.schedule_service import next_run
    cursor.execute(DELIVERY_SQL)
    cursor.execute("SELECT id, days, time_of_day, last_run_on FROM schedules")
    now = now_local()
    for sid, days, at, last_run_on in cursor.fetchall():
        # Something due today that has not gone out yet stays due today
        since = now if last_run_on == now.date() else now.replace(hour=0, minute=0, second=0, microsecond=0)
        cursor.execute("UPDATE schedules SET next_run_at = %s WHERE id = %s", (next_run(days, at, since), sid))


# routine: usual week. day_exceptions: one date that differs. A habit with per_week is a goal for every
# week from goal_from on. goal_weeks: the target agreed for one week, which wins over per_week; 0 means
# skipped, called_off lists days the user doesn't want, only_days overrides the habit's for that week. A goal's sessions are todos with habit_id. plan_drafts: a plan the user has been shown and not answered.
PLANNING_SQL = """
    CREATE TABLE IF NOT EXISTS routine (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id),
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('work', 'sleep', 'other')),
        days TEXT NOT NULL,
        start_time TIME NOT NULL,
        end_time TIME NOT NULL
    );
    CREATE TABLE IF NOT EXISTS day_exceptions (
        user_id INTEGER NOT NULL REFERENCES users (id),
        day DATE NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('off', 'hours', 'away')),
        start_time TIME,
        end_time TIME,
        PRIMARY KEY (user_id, day),
        CHECK (kind <> 'hours' OR (start_time IS NOT NULL AND end_time IS NOT NULL))
    );
    ALTER TABLE habits
        ADD COLUMN IF NOT EXISTS per_week SMALLINT CHECK (per_week BETWEEN 1 AND 7),
        ADD COLUMN IF NOT EXISTS minutes SMALLINT NOT NULL DEFAULT 60,
        ADD COLUMN IF NOT EXISTS prefer TEXT NOT NULL DEFAULT 'any',
        ADD COLUMN IF NOT EXISTS only_days TEXT,
        ADD COLUMN IF NOT EXISTS goal_from DATE,
        ADD COLUMN IF NOT EXISTS offered_week DATE;
    CREATE TABLE IF NOT EXISTS goal_weeks (
        habit_id INTEGER NOT NULL REFERENCES habits (id) ON DELETE CASCADE,
        monday DATE NOT NULL,
        target SMALLINT NOT NULL CHECK (target BETWEEN 0 AND 7),
        called_off DATE[] NOT NULL DEFAULT '{}',
        only_days TEXT,
        PRIMARY KEY (habit_id, monday)
    );
    ALTER TABLE todos
        ADD COLUMN IF NOT EXISTS minutes SMALLINT CHECK (minutes BETWEEN 1 AND 1440),
        ADD COLUMN IF NOT EXISTS habit_id INTEGER REFERENCES habits (id) ON DELETE SET NULL;
    CREATE TABLE IF NOT EXISTS plan_drafts (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        habit_id INTEGER REFERENCES habits (id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        monday DATE NOT NULL,
        goal JSONB NOT NULL,
        repeats BOOLEAN NOT NULL,
        fresh BOOLEAN NOT NULL,
        done_days JSONB NOT NULL,
        sessions JSONB NOT NULL,
        drop_ids INTEGER[] NOT NULL,
        created_at TIMESTAMP NOT NULL
    );
"""

# Copies of the user's iCloud calendars, replaced as a whole on each round. feed: a hash of the link, which itself is
# never stored. ends_at is exclusive. ok_at: the last time the calendar came through.
CALENDAR_SQL = """
    CREATE TABLE IF NOT EXISTS calendar_feeds (
        feed TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        added_at TIMESTAMP NOT NULL,
        ok_at TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS calendar_events (
        id BIGSERIAL PRIMARY KEY,
        feed TEXT NOT NULL REFERENCES calendar_feeds (feed) ON DELETE CASCADE,
        title TEXT NOT NULL,
        location TEXT,
        starts_at TIMESTAMP NOT NULL,
        ends_at TIMESTAMP NOT NULL,
        all_day BOOLEAN NOT NULL,
        busy BOOLEAN NOT NULL
    );
    CREATE INDEX IF NOT EXISTS calendar_events_feed ON calendar_events (feed, starts_at);
"""


# mail_accounts: read_up_to is how far a mailbox was read. mails: level is what the sorting decided, answer what the user said with a
# button ('missed': it was skipped and mattered, 'seen': dealt with, which teaches nothing). mail_senders: the user's rule for one address.
MAIL_SQL = """
    ALTER TABLE schedules DROP CONSTRAINT IF EXISTS schedules_ask_check;
    ALTER TABLE schedules ADD CONSTRAINT schedules_ask_check CHECK (ask IN ('day', 'week', 'mail'));
    CREATE TABLE IF NOT EXISTS mail_accounts (
        user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        added_at TIMESTAMP NOT NULL,
        read_up_to TIMESTAMP,
        PRIMARY KEY (user_id, name)
    );
    CREATE TABLE IF NOT EXISTS mails (
        id BIGSERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        account TEXT NOT NULL,
        message_id TEXT NOT NULL,
        icloud BOOLEAN NOT NULL,
        sender TEXT NOT NULL,
        address TEXT NOT NULL,
        subject TEXT NOT NULL,
        gist TEXT NOT NULL,
        level TEXT NOT NULL CHECK (level IN ('urgent', 'important', 'unsure', 'skip')),
        suspicious BOOLEAN NOT NULL,
        received_at TIMESTAMP NOT NULL,
        shown_at TIMESTAMP,
        answer TEXT CHECK (answer IN ('todo', 'ignore', 'always', 'missed')),
        answered_at TIMESTAMP,
        UNIQUE (user_id, account, message_id)
    );
    CREATE INDEX IF NOT EXISTS mails_received ON mails (user_id, received_at);
    CREATE TABLE IF NOT EXISTS mail_senders (
        id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        address TEXT NOT NULL,
        rule TEXT NOT NULL CHECK (rule IN ('always', 'never')),
        UNIQUE (user_id, address)
    );
"""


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


def _ask_instead_of_brief(cursor):
    """The morning brief and weekly review become questions, at the times the user has them now."""
    from app.services.schedule_service import DEFAULT_SCHEDULES
    new = {s["ask"]: s for s in DEFAULT_SCHEDULES if s.get("ask")}
    for old, ask in (("morning brief", "day"), ("weekly review", "week")):
        cursor.execute("""UPDATE schedules SET name = %s, instruction = %s, ask = %s, todo_buttons = FALSE
                          WHERE lower(name) = %s AND todo_title IS NULL AND NOT checklist""",
                       (new[ask]["name"], new[ask]["instruction"], ask, old))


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
