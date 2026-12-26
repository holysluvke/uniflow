import imaplib
import email
import os

from email.header import decode_header
from email.utils import parseaddr
from dotenv import load_dotenv

import sqlite3
from pathlib import Path
from datetime import datetime, timezone

from mcp.server import MCPServer

import requests


# Путь к базе данных
BASE_DIR = Path(__file__).resolve().parent.parent
DB_DIR = BASE_DIR / "data"
DB_PATH = DB_DIR / "uniflow.db"

load_dotenv(BASE_DIR / ".env")

YANDEX_EMAIL = os.getenv("YANDEX_EMAIL")
YANDEX_APP_PASSWORD = os.getenv("YANDEX_APP_PASSWORD")

IMAP_HOST = "imap.ya.ru"
IMAP_PORT = 993

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
TELEGRAM_API = "https://api.telegram.org"

mcp = MCPServer(
    name="uniflow",
    version="1.0.0",
    instructions="MCP-сервер учебного проекта UniFlow."
)


def get_connection():
    """Создаёт подключение к SQLite."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_database():
    """Создаёт таблицу задач, если её ещё нет."""
    DB_DIR.mkdir(parents=True, exist_ok=True)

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


@mcp.tool()
def ping() -> str:
    """Проверяет доступность MCP-сервера."""
    return "UniFlow MCP работает!"


@mcp.tool()
def add_task(
    title: str,
    course: str = "",
    description: str = "",
    deadline_at: str = ""
) -> dict:
    """Добавляет учебную задачу в SQLite."""

    if not title.strip():
        return {"success": False, "error": "Название задачи не может быть пустым."}

    created_at = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO tasks (
                title, course, description, deadline_at, created_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (title, course, description, deadline_at, created_at))

        task_id = cursor.lastrowid

    return {
        "success": True,
        "task_id": task_id,
        "message": f"Задача '{title}' добавлена."
    }


@mcp.tool()
def list_tasks(status: str = "all") -> list:
    """Возвращает задачи. Можно фильтровать по статусу."""

    with get_connection() as conn:
        if status == "all":
            rows = conn.execute("""
                SELECT * FROM tasks ORDER BY id DESC
            """).fetchall()
        else:
            rows = conn.execute("""
                SELECT * FROM tasks
                WHERE status = ?
                ORDER BY id DESC
            """, (status,)).fetchall()

    return [dict(row) for row in rows]


@mcp.tool()
def get_task(task_id: int) -> dict:
    """Возвращает одну задачу по её ID."""

    with get_connection() as conn:
        row = conn.execute("""
            SELECT * FROM tasks WHERE id = ?
        """, (task_id,)).fetchone()

    if row is None:
        return {"success": False, "error": "Задача не найдена."}

    return dict(row)


@mcp.tool()
def complete_task(task_id: int) -> dict:
    """Отмечает задачу выполненной."""

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE tasks
            SET status = 'done'
            WHERE id = ?
        """, (task_id,))

        if cursor.rowcount == 0:
            return {"success": False, "error": "Задача не найдена."}

    return {
        "success": True,
        "message": f"Задача {task_id} отмечена выполненной."
    }



def connect_to_mail():
    """Подключается к Яндекс.Почте через IMAP."""

    if not YANDEX_EMAIL or not YANDEX_APP_PASSWORD:
        raise ValueError("Не заданы настройки Яндекс.Почты в .env")

    mail = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    mail.login(YANDEX_EMAIL, YANDEX_APP_PASSWORD)

    return mail


def decode_mime_header(value):
    """Декодирует тему и другие MIME-заголовки."""

    if not value:
        return ""

    decoded_parts = decode_header(value)
    result = []

    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            result.append(
                part.decode(charset or "utf-8", errors="replace")
            )
        else:
            result.append(part)

    return "".join(result)


def extract_email_body(message):
    """Извлекает текстовую часть письма."""

    parts = message.walk() if message.is_multipart() else [message]

    for part in parts:
        if part.get_content_type() != "text/plain":
            continue

        if part.get_content_disposition() == "attachment":
            continue

        payload = part.get_payload(decode=True)

        if payload is None:
            continue

        charset = part.get_content_charset() or "utf-8"

        return payload.decode(charset, errors="replace")

    return "Текстовая версия письма отсутствует."


@mcp.tool()
def list_unread_emails(limit: int = 10) -> dict:
    """Возвращает список последних непрочитанных писем."""

    if not 1 <= limit <= 50:
        return {"success": False, "error": "Лимит должен быть от 1 до 50."}

    mail = None

    try:
        mail = connect_to_mail()

        status, _ = mail.select("INBOX", readonly=True)

        if status != "OK":
            return {"success": False, "error": "Не удалось открыть входящие."}

        status, data = mail.uid("search", None, "UNSEEN")

        if status != "OK":
            return {"success": False, "error": "Не удалось получить письма."}

        uids = data[0].split()
        selected_uids = uids[-limit:][::-1]

        emails = []

        for uid in selected_uids:
            status, response = mail.uid(
                "fetch",
                uid,
                "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
            )

            if status != "OK" or not response or not response[0]:
                continue

            raw_header = response[0][1]
            message = email.message_from_bytes(raw_header)

            emails.append({
                "uid": uid.decode(),
                "from": decode_mime_header(message.get("From")),
                "subject": decode_mime_header(message.get("Subject")),
                "date": message.get("Date", "")
            })

        return {
            "success": True,
            "count": len(emails),
            "emails": emails
        }

    except Exception as error:
        return {
            "success": False,
            "error": f"Ошибка почты: {type(error).__name__}: {error}"
        }

    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass


@mcp.tool()
def get_email(uid: str) -> dict:
    """Получает содержимое письма по UID из входящих."""

    if not uid.isdigit():
        return {"success": False, "error": "UID должен быть числом."}

    mail = None

    try:
        mail = connect_to_mail()

        status, _ = mail.select("INBOX", readonly=True)

        if status != "OK":
            return {"success": False, "error": "Не удалось открыть входящие."}

        status, response = mail.uid(
            "fetch",
            uid,
            "(BODY.PEEK[])"
        )

        if status != "OK" or not response or not response[0]:
            return {"success": False, "error": "Письмо не найдено."}

        raw_message = response[0][1]
        message = email.message_from_bytes(raw_message)

        return {
            "success": True,
            "uid": uid,
            "from": decode_mime_header(message.get("From")),
            "sender": parseaddr(
                decode_mime_header(message.get("From"))
            )[1],
            "to": decode_mime_header(message.get("To")),
            "subject": decode_mime_header(message.get("Subject")),
            "date": message.get("Date", ""),
            "body": extract_email_body(message)[:8000]
        }

    except Exception as error:
        return {
            "success": False,
            "error": f"Ошибка почты: {type(error).__name__}: {error}"
        }

    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass




@mcp.tool()
def check_connection() -> dict:
    """Проверяет доступность Telegram-бота."""

    if not TELEGRAM_BOT_TOKEN:
        return {"success": False, "error": "Не задан TELEGRAM_BOT_TOKEN."}

    try:
        response = requests.get(
            f"{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/getMe",
            timeout=10
        )
        response.raise_for_status()
        data = response.json()

        if not data.get("ok"):
            return {"success": False, "error": data}

        bot = data["result"]

        return {
            "success": True,
            "bot_name": bot["first_name"],
            "username": bot.get("username")
        }

    except requests.RequestException as error:
        return {"success": False, "error": str(error)}


@mcp.tool()
def send_message(text: str, chat_id: str = "") -> dict:
    """Отправляет сообщение через Telegram-бота."""

    if not TELEGRAM_BOT_TOKEN:
        return {"success": False, "error": "Не задан токен бота."}

    target_chat = chat_id or TELEGRAM_CHAT_ID

    if not target_chat:
        return {"success": False, "error": "Не задан chat_id."}

    if not text.strip():
        return {"success": False, "error": "Сообщение пустое."}

    try:
        response = requests.post(
            f"{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={
                "chat_id": target_chat,
                "text": text
            },
            timeout=10
        )
        response.raise_for_status()
        data = response.json()

        if not data.get("ok"):
            return {"success": False, "error": data}

        return {
            "success": True,
            "message_id": data["result"]["message_id"],
            "chat_id": str(data["result"]["chat"]["id"])
        }

    except requests.RequestException as error:
        return {"success": False, "error": str(error)}



if __name__ == "__main__":
    init_database()
    mcp.run(transport="stdio")
