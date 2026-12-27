import sqlite3
from pathlib import Path
from contextlib import contextmanager

BASE_DIR = Path(__file__).resolve().parents[1]

DB_DIR = BASE_DIR / "data"
DB_PATH = DB_DIR / "uniflow.db"


@contextmanager
def get_connection():
    """Создаёт и гарантированно закрывает подключение к SQLite."""

    DB_DIR.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database():
    """Создаёт таблицу задач, если её ещё нет."""

    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                course TEXT,
                description TEXT,
                deadline_at TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS processed_emails (
                uid TEXT PRIMARY KEY,
                processed_at TEXT NOT NULL
            )
        """)


def insert_task(
    title: str,
    course: str,
    description: str,
    deadline_at: str,
    created_at: str
) -> int:
    """Сохраняет задачу и возвращает её ID."""

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO tasks (
                title,
                course,
                description,
                deadline_at,
                created_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            title,
            course,
            description,
            deadline_at,
            created_at
        ))

        return cursor.lastrowid


def select_tasks(status: str = "all") -> list[dict]:
    """Получает список задач с необязательной фильтрацией."""

    with get_connection() as conn:
        if status == "all":
            rows = conn.execute("""
                SELECT * FROM tasks
                ORDER BY id DESC
            """).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM tasks
                WHERE status = ?
                ORDER BY id DESC
            """, (status,)).fetchall()

        return [dict(row) for row in rows]


def select_task(task_id: int) -> dict | None:
    """Получает одну задачу по ID."""

    with get_connection() as conn:
        row = conn.execute("""
            SELECT * FROM tasks
            WHERE id = ?
        """, (task_id,)).fetchone()

        return dict(row) if row else None


def update_task_status(task_id: int, status: str) -> bool:
    """Изменяет статус задачи. Возвращает True, если задача найдена."""

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE tasks
            SET status = ?
            WHERE id = ?
        """, (status, task_id))

        return cursor.rowcount > 0


def save_email_tasks(
    uid: str,
    tasks: list[dict],
    processed_at: str
) -> dict:
    """Сохраняет задачи из письма, если оно ещё не обрабатывалось."""

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT OR IGNORE INTO processed_emails (uid, processed_at)
            VALUES (?, ?)""", 
            (uid, processed_at)
        )

        if cursor.rowcount == 0:
            return {
                "success": True,
                "duplicate": True,
                "created_count": 0,
                "message": f"Письмо {uid} уже обработано."
            }

        created_count = 0

        for task in tasks:
            conn.execute("""
                INSERT INTO tasks (
                    title,
                    course,
                    description,
                    deadline_at,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                task["title"],
                task.get("course", ""),
                task.get("description", ""),
                task.get("deadline_at", ""),
                processed_at
            ))

            created_count += 1

        return {
            "success": True,
            "duplicate": False,
            "created_count": created_count,
            "message": f"Из письма {uid} добавлено задач: {created_count}."
        }