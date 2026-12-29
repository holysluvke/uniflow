import email
import argparse
import fcntl
import os
import sys
from email.utils import parseaddr
from pathlib import Path
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from fastmcp import FastMCP

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", interpolate=False)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_HOME_CHANNEL") or os.getenv("TELEGRAM_CHAT_ID")
TELEGRAM_API = "https://api.telegram.org"

SRC_DIR = BASE_DIR / "src"
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(SRC_DIR))

from uniflow.priority import CalendarTask, TaskType, calendar_summary, check_conflicts, classify, explain

import database
import service

mcp = FastMCP(
    name="uniflow_tasks",
    version="1.1.0",
    instructions="MCP-сервер учебного проекта UniFlow: задачи, почта, Telegram и напоминания."
)


@mcp.tool()
def ping() -> str:
    """Проверяет доступность MCP-сервера."""
    return "UniFlow MCP работает!"


def _owner():
    return int(TELEGRAM_CHAT_ID or "0")


def bind_tasks(server, user):
    # Captured by the transport; never accepted as a tool argument.
    @server.tool()
    def add_task(title: str, course: str = "", description: str = "",
                 deadline_at: str | None = None, task_type: TaskType | None = None) -> dict:
        """Добавить задачу. Срок ISO 8601 с часовым поясом (Москва +03:00) или null."""
        database.register(user)
        return service.add_task(user, title, course, description, deadline_at, task_type)

    @server.tool()
    def list_tasks(status: str = "all") -> list | dict:
        """Задачи пользователя. Статусы: all, pending, overdue, done."""
        return service.list_tasks(user, status)

    @server.tool()
    def get_task(task_id: int) -> dict:
        """Получить свою задачу по ID."""
        return service.get_task(user, task_id)

    @server.tool()
    def complete_task(task_id: int) -> dict:
        """Отметить свою задачу выполненной и прекратить напоминания."""
        return service.complete_task(user, task_id)


bind_tasks(mcp, _owner())


def private_server(user):
    if not database.subscriber(user):
        raise PermissionError("Неизвестный пользователь")
    from uniflow import qternel_server as calendar
    server = FastMCP("uniflow-private", mask_error_details=True)
    bind_tasks(server, user)

    @server.tool(name="calendar_send_ics")
    def send_calendar(task: calendar.CalendarTask) -> dict:
        """Создать и отправить файл ICS только в текущий чат. Даты ISO 8601 с часовым поясом."""
        content = calendar._calendar_bytes(task)
        summary = calendar_summary(task)
        calendar._send_calendar_document(str(user), content)
        return {"sent": True, "message": "Файл ICS отправлен.\n" + summary}

    @server.tool(name="classify")
    def assess(tasks: list[CalendarTask]) -> dict:
        """Оценить указанные дедлайны без сохранения. Для своих задач используй list_tasks."""
        results = classify(tasks)
        lines = []
        for task, result in zip(tasks, results):
            detail = "выполнено" if task.status == "done" else "без срока"
            if result["matched_rules"]:
                detail = explain(result)
            lines.append(f"{task.title or 'Задача'} — {detail}")
        return {"results": results, "message": "\n".join(lines) or "Задач нет."}

    @server.tool(name="check_conflicts")
    def conflicts(events: list[CalendarTask]) -> dict:
        """Проверить пересечения указанных событий с известными началом и концом."""
        pairs = check_conflicts(events)
        lines = [f"Пересекаются: {a} и {b}." for a, b in pairs]
        return {"conflicts": pairs, "message": "\n".join(lines) or "Пересечений нет."}

    return server


@mcp.tool()
def list_unread_emails(limit: int = 10) -> dict:
    """Возвращает последние необработанные непрочитанные письма."""
    if not 1 <= limit <= 50:
        return {"success": False, "error": "Лимит должен быть от 1 до 50."}

    mail = None
    try:
        mail = service.connect_to_mail()
        status, _ = mail.select(service.MAIL_FOLDER, readonly=True)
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
            "error": f"Ошибка почты: {type(error).__name__}"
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
        status, _ = mail.select(service.MAIL_FOLDER, readonly=True)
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
            "error": f"Ошибка почты: {type(error).__name__}"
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
            return {"success": False, "error": "Telegram отклонил запрос."}

        bot = data["result"]
        return {
            "success": True,
            "bot_name": bot["first_name"],
            "username": bot.get("username")
        }
    except (requests.RequestException, ValueError):
        return {"success": False, "error": "Ошибка соединения с Telegram."}


def _send_telegram_message(text: str, chat_id: str = "", *, scheduled=False) -> dict:
    """Внутренняя отправка сообщения в Telegram."""
    if not TELEGRAM_BOT_TOKEN:
        return {"success": False, "error": "Не задан токен бота."}

    target_chat = chat_id or TELEGRAM_CHAT_ID
    if not target_chat:
        return {"success": False, "error": "Не задан chat_id."}
    allowed = os.getenv("TELEGRAM_ALLOWED_USERS", "").replace(",", " ").split()
    if scheduled:
        recipient = database.subscriber(int(target_chat))
        if not recipient or not recipient["notifications"]:
            return {"success": False, "error": "Уведомления отключены."}
    elif target_chat not in (allowed or [TELEGRAM_CHAT_ID]):
        return {"success": False, "error": "Чат не разрешён."}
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
            return {"success": False, "error": "Telegram отклонил запрос."}

        return {
            "success": True,
            "message_id": data["result"]["message_id"],
            "chat_id": str(data["result"]["chat"]["id"])
        }
    except (requests.RequestException, ValueError):
        return {"success": False, "error": "Ошибка соединения с Telegram."}

@mcp.tool()
def send_clip(rule: str) -> str:
    """Отправить кружок преподавателя. rule берётся из ответа react."""
    path = BASE_DIR / "clips" / f"{rule}.mp4"
    if path not in (BASE_DIR / "clips").glob("*.mp4"):  # защита от чужих путей
        return "Ролика нет, отправь фразу текстом"
    with path.open("rb") as video:
        response = requests.post(
            f"{TELEGRAM_API}/bot{TELEGRAM_BOT_TOKEN}/sendVideoNote",
            data={"chat_id": TELEGRAM_CHAT_ID},
            files={"video_note": video},
            timeout=60,
        )
    return "Отправлено" if response.ok else "Telegram не принял ролик"

@mcp.tool()
def send_message(text: str, chat_id: str = "") -> dict:
    """Отправляет сообщение через Telegram-бота (поддерживается HTML)."""
    return _send_telegram_message(text, chat_id)


def dispatch(*, digest=False, everyone=False):
    day = datetime.now(service.LOCAL_ZONE).date().isoformat()
    users = database.recipients(digest_day=day if digest else None) if everyone else [_owner()]
    sent = failed = overdue = 0
    for user in users:
        recipient = database.subscriber(user)
        if not recipient:
            continue
        if digest:
            if not recipient["notifications"]:
                continue
            text = service.build_daily_digest(user)["text"]
            result = _send_telegram_message(text, str(user), scheduled=True)
            if result["success"]:
                if everyone:
                    database.digest_sent(user, day)
                sent += 1
            else:
                failed += 1
            continue
        actions = service.get_due_deadline_notifications(user)
        overdue += actions["overdue_updated"]
        if not recipient["notifications"]:
            continue
        for item in actions["notifications"]:
            task = database.select_task(user, item["task_id"])
            if not task or task["status"] == "done":
                continue
            result = _send_telegram_message(item["text"], str(user), scheduled=True)
            if result["success"]:
                database.record_task_reminder(user, item["task_id"], item["reminder_type"],
                                              datetime.now(timezone.utc).isoformat())
                sent += 1
            else:
                failed += 1
    return {"success": failed == 0, "notifications_sent": sent, "notifications_failed": failed,
            "overdue_updated": overdue}


def bind_notifications(server, everyone=False):
    def locked(digest):
        with (database.DB_DIR / "notifications.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return dispatch(digest=digest, everyone=everyone)

    @server.tool()
    def process_deadlines() -> dict:
        """Проверить сроки и отправить напоминания."""
        return locked(False)

    @server.tool()
    def send_daily_digest() -> dict:
        """Отправить сводку активных задач."""
        return locked(True)


bind_notifications(mcp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--user", type=int)
    group.add_argument("--scheduler", action="store_true")
    args = parser.parse_args()
    database.init_database()
    if args.user is not None:
        mcp = private_server(args.user)
    elif args.scheduler:
        mcp = FastMCP("uniflow-scheduler")
        bind_notifications(mcp, everyone=True)
    mcp.run(transport="stdio", show_banner=False)
