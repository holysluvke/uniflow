import email
import os
import sys
from email.utils import parseaddr
from pathlib import Path
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from mcp.server import MCPServer

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
TELEGRAM_API = "https://api.telegram.org"

SRC_DIR = BASE_DIR / "src"
sys.path.insert(0, str(SRC_DIR))

import database
import service

mcp = MCPServer(
    name="uniflow",
    version="1.1.0",
    instructions="MCP-сервер учебного проекта UniFlow: задачи, почта, Telegram и напоминания."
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
    """Возвращает задачи. Статусы: all, pending, overdue, done."""
    return service.list_tasks(status)


@mcp.tool()
def get_task(task_id: int) -> dict:
    """Получает задачу по её ID."""
    return service.get_task(task_id)


@mcp.tool()
def complete_task(task_id: int) -> dict:
    """Отмечает задачу выполненной; напоминания по ней прекращаются."""
    return service.complete_task(task_id)


@mcp.tool()
def save_email_tasks(uid: str, tasks: list[dict]) -> dict:
    """Сохраняет задачи, извлечённые из письма."""
    return service.save_email_tasks(uid, tasks)


@mcp.tool()
def list_unread_emails(limit: int = 10) -> dict:
    """Возвращает последние необработанные непрочитанные письма."""
    if not 1 <= limit <= 50:
        return {"success": False, "error": "Лимит должен быть от 1 до 50."}

    mail = None
    try:
        mail = service.connect_to_mail()
        status, _ = mail.select("INBOX", readonly=True)
        if status != "OK":
            return {"success": False, "error": "Не удалось открыть входящие."}

        status, data = mail.uid("search", None, "UNSEEN")
        if status != "OK":
            return {"success": False, "error": "Не удалось получить письма."}

        uids = data[0].split()
        uid_strings = [uid.decode("utf-8") for uid in uids]
        uid_strings = service.filter_unprocessed_email_uids(uid_strings)
        uid_strings = uid_strings[-limit:][::-1]

        emails = []
        for uid in uid_strings:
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
                # uid_strings уже содержит строки, decode() здесь не нужен.
                "uid": uid,
                "from": service.decode_mime_header(message.get("From")),
                "subject": service.decode_mime_header(message.get("Subject")),
                "date": message.get("Date", "")
            })

        return {"success": True, "count": len(emails), "emails": emails}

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
    """Получает содержимое письма по UID, не помечая его прочитанным."""
    if not uid.isdigit():
        return {"success": False, "error": "UID должен быть числом."}

    mail = None
    try:
        mail = service.connect_to_mail()
        status, _ = mail.select("INBOX", readonly=True)
        if status != "OK":
            return {"success": False, "error": "Не удалось открыть входящие."}

        status, response = mail.uid("fetch", uid, "(BODY.PEEK[])")
        if status != "OK" or not response or not response[0]:
            return {"success": False, "error": "Письмо не найдено."}

        message = email.message_from_bytes(response[0][1])
        from_header = service.decode_mime_header(message.get("From"))
        return {
            "success": True,
            "uid": uid,
            "from": from_header,
            "sender": parseaddr(from_header)[1],
            "to": service.decode_mime_header(message.get("To")),
            "subject": service.decode_mime_header(message.get("Subject")),
            "date": message.get("Date", ""),
            "body": service.extract_email_body(message)[:8000]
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


def _send_telegram_message(text: str, chat_id: str = "") -> dict:
    """Внутренняя отправка сообщения в Telegram."""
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
                "text": text,
                "parse_mode": "HTML"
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


@mcp.tool()
def send_message(text: str, chat_id: str = "") -> dict:
    """Отправляет сообщение через Telegram-бота (поддерживается HTML)."""
    return _send_telegram_message(text, chat_id)


@mcp.tool()
def process_deadlines() -> dict:
    """Проверяет дедлайны, отправляет напоминания и отмечает просрочку.

    Планировщик Hermes должен вызывать этот инструмент раз в 15 минут.
    Инструмент сам отправляет уведомления в Telegram.
    """
    actions = service.get_due_deadline_notifications()
    sent = []
    failed = []

    for reminder in actions["notifications"]:
        result = _send_telegram_message(reminder["text"])
        if not result.get("success"):
            failed.append({
                "task_id": reminder["task_id"],
                "reminder_type": reminder["reminder_type"],
                "error": result.get("error", "Неизвестная ошибка Telegram")
            })
            continue

        try:
            recorded = database.record_task_reminder(
                task_id=reminder["task_id"],
                reminder_type=reminder["reminder_type"],
                sent_at=datetime.now(timezone.utc).isoformat()
            )
            sent.append({
                "task_id": reminder["task_id"],
                "reminder_type": reminder["reminder_type"],
                "recorded": recorded
            })
        except Exception as error:
            # Сообщение уже ушло; ошибка записи может привести к повторной отправке.
            failed.append({
                "task_id": reminder["task_id"],
                "reminder_type": reminder["reminder_type"],
                "error": f"Сообщение отправлено, но запись в БД не удалась: {error}"
            })

    return {
        "success": len(failed) == 0,
        "overdue_updated": actions["overdue_updated"],
        "notifications_sent": len(sent),
        "notifications_failed": len(failed),
        "sent": sent,
        "failed": failed,
        "skipped_deadline_task_ids": actions["skipped_deadline_task_ids"]
    }


@mcp.tool()
def send_daily_digest() -> dict:
    """Формирует и отправляет утреннюю сводку активных задач в Telegram."""
    digest = service.build_daily_digest()
    result = _send_telegram_message(digest["text"])
    if not result.get("success"):
        return {"success": False, "error": result.get("error")}

    return {
        "success": True,
        "message": "Ежедневная сводка отправлена.",
        "counts": digest["counts"],
        "telegram_message_id": result.get("message_id")
    }


if __name__ == "__main__":
    database.init_database()
    mcp.run(transport="stdio")
