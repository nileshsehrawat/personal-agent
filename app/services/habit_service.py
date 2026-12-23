import psycopg2
from datetime import timedelta
from app.config import now_local
from app.db_service import get_connection

def create_habit(user_id, name, frequency='daily'):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO habits (user_id, name, frequency) VALUES (%s, %s, %s) RETURNING id",
        (user_id, name, frequency)
    )
    habit_id = cursor.fetchone()[0]
    conn.commit()
    conn.close()
    return habit_id

def log_habit(user_id, habit_id):
    """Logs the habit for today. Returns False if the habit is not the user's or is already logged today."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT 1 FROM habits WHERE id = %s AND user_id = %s", (habit_id, user_id))
        if not cursor.fetchone():
            return False
        cursor.execute(
            "INSERT INTO habit_logs (habit_id, logged_at) VALUES (%s, %s)",
            (habit_id, now_local().date())
        )
        conn.commit()
        return True
    except psycopg2.IntegrityError:
        # UNIQUE(habit_id, logged_at): already logged today
        conn.rollback()
        return False
    finally:
        conn.close()

def list_habits(user_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM habits WHERE user_id = %s", (user_id,))
    habits = cursor.fetchall()
    conn.close()
    return habits

def get_streak(habit_id):
    """Consecutive days logged, ending today, or ending yesterday if today is not logged yet."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT logged_at FROM habit_logs WHERE habit_id = %s ORDER BY logged_at DESC", (habit_id,))
    dates = [row[0] for row in cursor.fetchall()]
    conn.close()

    if not dates:
        return 0

    today = now_local().date()
    expected = today if dates[0] == today else today - timedelta(days=1)
    streak = 0
    for d in dates:
        if d != expected:
            break
        streak += 1
        expected -= timedelta(days=1)
    return streak
