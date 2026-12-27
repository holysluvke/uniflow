import imaplib
import email
import os
from email.header import decode_header
from email.utils import parseaddr
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

YANDEX_EMAIL = os.getenv("YANDEX_EMAIL")
YANDEX_APP_PASSWORD = os.getenv("YANDEX_APP_PASSWORD")
IMAP_HOST = "imap.ya.ru"
IMAP_PORT = 993

from datetime import datetime, timezone
import database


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

    
def add_task(
    title: str,
    course: str = "",
    description: str = "",
    deadline_at: str = ""
) -> dict:
    """Добавляет новую учебную задачу."""

    if not title or not title.strip():
        return {
            "success": False,
            "error": "Название задачи не может быть пустым."
        }

    created_at = datetime.now(timezone.utc).isoformat()

    task_id = database.insert_task(
        title=title.strip(),
        course=course.strip(),
        description=description.strip(),
        deadline_at=deadline_at.strip(),
        created_at=created_at
    )

    return {
        "success": True,
        "task_id": task_id,
        "message": f"Задача '{title}' добавлена."
    }


def list_tasks(status: str = "all") -> list | dict:
    """Возвращает список задач."""

    allowed_statuses = {"all", "pending", "done"}

    if status not in allowed_statuses:
        return {
            "success": False,
            "error": "Допустимые статусы: all, pending, done."
        }

    return database.select_tasks(status)


def get_task(task_id: int) -> dict:
    """Возвращает задачу по ID."""

    if task_id <= 0:
        return {
            "success": False,
            "error": "ID задачи должен быть положительным числом."
        }

    task = database.select_task(task_id)

    if task is None:
        return {
            "success": False,
            "error": "Задача не найдена."
        }

    return task


def complete_task(task_id: int) -> dict:
    """Отмечает задачу выполненной."""

    if task_id <= 0:
        return {
            "success": False,
            "error": "ID задачи должен быть положительным числом."
        }

    task = database.select_task(task_id)

    if task is None:
        return {
            "success": False,
            "error": "Задача не найдена."
        }

    if task["status"] == "done":
        return {
            "success": True,
            "message": f"Задача {task_id} уже выполнена."
        }

    database.update_task_status(task_id, "done")

    return {
        "success": True,
        "message": f"Задача {task_id} отмечена выполненной."
    }



def save_email_tasks(uid: str, tasks: list[dict]) -> dict:
    """Проверяет и сохраняет задачи, извлечённые из письма."""

    if not uid or not uid.isdigit():
        return {
            "success": False,
            "error": "UID письма должен быть положительным числом."
        }

    if not isinstance(tasks, list):
        return {
            "success": False,
            "error": "Задачи должны передаваться списком."
        }

    normalized_tasks = []

    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            return {
                "success": False,
                "error": f"Задача №{index + 1} должна быть объектом."
            }

        title = task.get("title")

        if not isinstance(title, str) or not title.strip():
            return {
                "success": False,
                "error": f"У задачи №{index + 1} отсутствует название."
            }

        course = task.get("course", "")
        description = task.get("description", "")
        deadline_at = task.get("deadline_at", "")

        if not all(
            isinstance(value, str)
            for value in (course, description, deadline_at)
        ):
            return {
                "success": False,
                "error": f"Некорректные поля у задачи №{index + 1}."
            }

        normalized_tasks.append({
            "title": title.strip(),
            "course": course.strip(),
            "description": description.strip(),
            "deadline_at": deadline_at.strip()
        })

    processed_at = datetime.now(timezone.utc).isoformat()

    return database.save_email_tasks(
        uid=uid,
        tasks=normalized_tasks,
        processed_at=processed_at
    )