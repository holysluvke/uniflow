import imaplib
import email
import os
import sys
from email.header import decode_header
from email.utils import parseaddr
from dotenv import load_dotenv
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from mcp.server import MCPServer
import requests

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

SRC_DIR = BASE_DIR / "src"
sys.path.insert(0, str(SRC_DIR))

import database
import service



mcp = MCPServer(
    name="uniflow",
    version="1.0.0",
    instructions="MCP-сервер учебного проекта UniFlow."
)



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

    return service.add_task(
        title=title,
        course=course,
        description=description,
        deadline_at=deadline_at
    )


@mcp.tool()
def list_tasks(status: str = "all") -> list | dict:
    """Возвращает список задач с фильтрацией по статусу."""

    return service.list_tasks(status)


@mcp.tool()
def get_task(task_id: int) -> dict:
    """Получает задачу по её ID."""

    return service.get_task(task_id)


@mcp.tool()
def complete_task(task_id: int) -> dict:
    """Отмечает задачу выполненной."""

    return service.complete_task(task_id)


@mcp.tool()
def save_email_tasks(uid: str, tasks: list[dict]) -> dict:
    """Сохраняет задачи, извлечённые из письма."""
    return service.save_email_tasks(uid, tasks)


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
    database.init_database()
    mcp.run(transport="stdio")
