"""Owner-scoped task storage. Only the scheduler enumerates subscribers."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3

DB_DIR = Path(__file__).resolve().parents[1] / "data"
DB_PATH = DB_DIR / "uniflow.db"


@contextmanager
def get_connection():
    DB_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not DB_PATH.exists():
        DB_PATH.touch(mode=0o600, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_database(*, reset_legacy=False):
    with get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
        if columns and "telegram_user_id" not in columns:
            if not reset_legacy:
                raise RuntimeError("Требуется явная миграция старых задач UniFlow.")
            db.execute("DROP TABLE IF EXISTS task_reminders")
            db.execute("DROP TABLE tasks")
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            telegram_user_id INTEGER PRIMARY KEY CHECK(telegram_user_id>0),
            notifications INTEGER NOT NULL DEFAULT 1 CHECK(notifications IN (0,1)),
            last_digest TEXT, history TEXT NOT NULL DEFAULT '[]')""")
        db.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_user_id INTEGER NOT NULL REFERENCES users(telegram_user_id),
            title TEXT NOT NULL, course TEXT, description TEXT, deadline_at TEXT,
            status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL)""")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
        for name in ("task_type", "priority"):
            if name not in columns:
                db.execute(f"ALTER TABLE tasks ADD COLUMN {name} TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS tasks_owner ON tasks(telegram_user_id,status,id)")
        db.execute("""CREATE TABLE IF NOT EXISTS task_reminders (
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            reminder_type TEXT NOT NULL, sent_at TEXT NOT NULL,
            PRIMARY KEY(task_id,reminder_type))""")
        db.execute("""CREATE TABLE IF NOT EXISTS processed_emails (
            uid TEXT PRIMARY KEY, processed_at TEXT NOT NULL)""")


def register(user, enabled=None):
    if type(user) is not int or user <= 0:
        raise ValueError("Неверный ID Telegram")
    with get_connection() as db:
        first = db.execute("INSERT OR IGNORE INTO users(telegram_user_id) VALUES (?)", (user,)).rowcount
        if enabled is not None:
            db.execute("UPDATE users SET notifications=? WHERE telegram_user_id=?", (enabled, user))
        return bool(first)


def subscriber(user):
    with get_connection() as db:
        return db.execute("SELECT * FROM users WHERE telegram_user_id=?", (user,)).fetchone()


def save_history(user, history):
    with get_connection() as db:
        db.execute("UPDATE users SET history=? WHERE telegram_user_id=?", (history, user))


def recipients(*, digest_day=None):
    with get_connection() as db:
        if digest_day:
            rows = db.execute("""SELECT telegram_user_id FROM users
                WHERE notifications=1 AND last_digest IS NOT ?""", (digest_day,))
        else:
            rows = db.execute("""SELECT telegram_user_id FROM users u WHERE EXISTS
                (SELECT 1 FROM tasks t WHERE t.telegram_user_id=u.telegram_user_id
                 AND status!='done' AND deadline_at IS NOT NULL)""")
        return [r[0] for r in rows]


def digest_sent(user, day):
    with get_connection() as db:
        db.execute("UPDATE users SET last_digest=? WHERE telegram_user_id=?", (day, user))


def insert_task(user, title, course, description, deadline_at, created_at, task_type=None):
    with get_connection() as db:
        return db.execute("""INSERT INTO tasks
            (telegram_user_id,title,course,description,deadline_at,created_at,task_type)
            VALUES (?,?,?,?,?,?,?)""", (user,title,course,description,deadline_at,created_at,task_type)).lastrowid


def save_priorities(user, changes):
    if changes:
        with get_connection() as db:
            db.executemany("""UPDATE tasks SET priority=? WHERE telegram_user_id=?
                AND id=? AND status!='done'""", [(value, user, key) for key, value in changes])


def select_tasks(user, status="all"):
    with get_connection() as db:
        rows = db.execute("""SELECT * FROM tasks WHERE telegram_user_id=?
            AND (?='all' OR status=?) ORDER BY id DESC""", (user,status,status))
        return [dict(row) for row in rows]


def select_task(user, task_id):
    with get_connection() as db:
        row = db.execute("SELECT * FROM tasks WHERE telegram_user_id=? AND id=?", (user,task_id)).fetchone()
        return dict(row) if row else None


def update_task_status(user, task_id, status):
    with get_connection() as db:
        return bool(db.execute("""UPDATE tasks SET status=?,priority=NULL WHERE telegram_user_id=?
            AND id=? AND status!='done'""", (status,user,task_id)).rowcount)


def has_task_reminder(user, task_id, reminder_type):
    with get_connection() as db:
        return db.execute("""SELECT 1 FROM task_reminders r JOIN tasks t ON t.id=r.task_id
            WHERE t.telegram_user_id=? AND task_id=? AND reminder_type=?""",
            (user,task_id,reminder_type)).fetchone() is not None


def record_task_reminder(user, task_id, reminder_type, sent_at):
    with get_connection() as db:
        return bool(db.execute("""INSERT OR IGNORE INTO task_reminders
            SELECT id,?,? FROM tasks WHERE telegram_user_id=? AND id=?""",
            (reminder_type,sent_at,user,task_id)).rowcount)


def select_processed_email_uids():
    with get_connection() as db:
        return {row[0] for row in db.execute("SELECT uid FROM processed_emails")}
