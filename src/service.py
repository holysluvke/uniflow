import imaplib
import email
import os
import html
from datetime import datetime, timezone, timedelta
from email.header import decode_header
from pathlib import Path

from dotenv import load_dotenv

import database

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

YANDEX_EMAIL = os.getenv("YANDEX_EMAIL")
YANDEX_APP_PASSWORD = os.getenv("YANDEX_APP_PASSWORD")
IMAP_HOST = "imap.ya.ru"
IMAP_PORT = 993


# Почта ---------------------------------------------------------------------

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
            result.append(part.decode(charset or "utf-8", errors="replace"))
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


# Работа с задачами ---------------------------------------------------------

def add_task(
    title: str,
    course: str = "",
    description: str = "",
    deadline_at: str = ""
) -> dict:
    """Добавляет новую учебную задачу."""
    if not title or not title.strip():
        return {"success": False, "error": "Название задачи не может быть пустым."}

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
    allowed_statuses = {"all", "pending", "overdue", "done"}
    if status not in allowed_statuses:
        return {
            "success": False,
            "error": "Допустимые статусы: all, pending, overdue, done."
        }
    return database.select_tasks(status)


def get_task(task_id: int) -> dict:
    """Возвращает задачу по ID."""
    if task_id <= 0:
        return {"success": False, "error": "ID задачи должен быть положительным числом."}

    task = database.select_task(task_id)
    if task is None:
        return {"success": False, "error": "Задача не найдена."}
    return task


def complete_task(task_id: int) -> dict:
    """Отмечает задачу выполненной."""
    if task_id <= 0:
        return {"success": False, "error": "ID задачи должен быть положительным числом."}

    task = database.select_task(task_id)
    if task is None:
        return {"success": False, "error": "Задача не найдена."}

    if task["status"] == "done":
        return {"success": True, "message": f"Задача {task_id} уже выполнена."}

    database.update_task_status(task_id, "done")
    return {
        "success": True,
        "message": f"Задача {task_id} отмечена выполненной."
    }


def save_email_tasks(uid: str, tasks: list[dict]) -> dict:
    """Проверяет и сохраняет задачи, извлечённые из письма."""
    if not uid or not uid.isdigit():
        return {"success": False, "error": "UID письма должен быть положительным числом."}
    if not isinstance(tasks, list):
        return {"success": False, "error": "Задачи должны передаваться списком."}

    normalized_tasks = []
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            return {"success": False, "error": f"Задача №{index + 1} должна быть объектом."}

        title = task.get("title")
        if not isinstance(title, str) or not title.strip():
            return {"success": False, "error": f"У задачи №{index + 1} отсутствует название."}

        course = task.get("course", "")
        description = task.get("description", "")
        deadline_at = task.get("deadline_at", "")
        if not all(isinstance(value, str) for value in (course, description, deadline_at)):
            return {"success": False, "error": f"Некорректные поля у задачи №{index + 1}."}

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


def filter_unprocessed_email_uids(uids: list[str]) -> list[str]:
    """Оставляет только UID писем, которые ещё не обрабатывались."""
    processed_uids = database.select_processed_email_uids()
    return [uid for uid in uids if uid not in processed_uids]


# Напоминания и дедлайны -----------------------------------------------------

def _parse_deadline(value: str | None) -> datetime | None:
    """Разбирает ISO-8601. Дату без часового пояса считает местным временем ПК."""
    if not value or not isinstance(value, str):
        return None

    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def _format_deadline(deadline_utc: datetime) -> str:
    """Показывает дедлайн во временной зоне компьютера, где работает Hermes."""
    return deadline_utc.astimezone().strftime("%d.%m.%Y в %H:%M")


def get_due_deadline_notifications(now: datetime | None = None) -> dict:
    """Обновляет просроченные статусы и возвращает ещё не отправленные уведомления.

    Напоминание выбирается по ближайшему актуальному интервалу:
    больше 2 и до 3 часов — 3h; больше 1 и до 2 часов — 2h;
    от 0 до 1 часа — 1h. Поэтому при пропуске запуска старые напоминания
    не отправляются пачкой задним числом.
    """
    current_utc = (now or datetime.now().astimezone()).astimezone(timezone.utc)
    notifications = []
    overdue_updated = 0
    skipped_deadlines = []

    for task in database.select_tasks("all"):
        if task["status"] not in {"pending", "overdue"}:
            continue

        deadline_utc = _parse_deadline(task.get("deadline_at"))
        if deadline_utc is None:
            if task.get("deadline_at"):
                skipped_deadlines.append(task["id"])
            continue

        remaining = deadline_utc - current_utc
        reminder_type = None
        title = html.escape(task["title"])
        course = html.escape(task.get("course") or "")
        course_line = f"\nДисциплина: {course}" if course else ""
        deadline_text = _format_deadline(deadline_utc)

        if remaining <= timedelta(0):
            if task["status"] == "pending":
                database.update_task_status(task["id"], "overdue")
                overdue_updated += 1
            reminder_type = "overdue"
            message = (
                f"<b>Дедлайн прошёл</b>\n{title}{course_line}\n"
                f"Срок сдачи: {deadline_text}\n"
                "Задача не отмечена как выполненная."
            )
        elif task["status"] == "pending":
            if timedelta(hours=2) < remaining <= timedelta(hours=3):
                reminder_type = "3_hours"
                label = "Осталось 3 часа"
            elif timedelta(hours=1) < remaining <= timedelta(hours=2):
                reminder_type = "2_hours"
                label = "Осталось 2 часа"
            elif timedelta(0) < remaining <= timedelta(hours=1):
                reminder_type = "1_hour"
                label = "Остался 1 час"
            else:
                continue

            message = (
                f"<b>{label} до дедлайна</b>\n{title}{course_line}\n"
                f"Срок сдачи: {deadline_text}"
            )
        else:
            continue

        if database.has_task_reminder(task["id"], reminder_type):
            continue

        notifications.append({
            "task_id": task["id"],
            "reminder_type": reminder_type,
            "text": message
        })

    return {
        "success": True,
        "overdue_updated": overdue_updated,
        "notifications": notifications,
        "skipped_deadline_task_ids": skipped_deadlines
    }


def build_daily_digest(now: datetime | None = None) -> dict:
    """Формирует текстовую HTML-сводку с группировкой задач для Telegram."""
    current = now or datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()

    current_local = current.astimezone()
    current_utc = current_local.astimezone(timezone.utc)
    today = current_local.date()
    week_end = today + timedelta(days=7)

    groups = {
        "overdue": [],
        "today": [],
        "next_week": [],
        "no_deadline": []
    }

    for task in database.select_tasks("all"):
        if task["status"] == "done":
            continue

        deadline_utc = _parse_deadline(task.get("deadline_at"))
        if deadline_utc is None:
            groups["no_deadline"].append((task, None))
            continue

        deadline_local = deadline_utc.astimezone()
        if task["status"] == "overdue" or deadline_utc <= current_utc:
            groups["overdue"].append((task, deadline_utc))
        elif deadline_local.date() == today:
            groups["today"].append((task, deadline_utc))
        elif today < deadline_local.date() <= week_end:
            groups["next_week"].append((task, deadline_utc))

    for key in ("overdue", "today", "next_week"):
        groups[key].sort(key=lambda item: (item[1], item[0]["id"]))
    groups["no_deadline"].sort(key=lambda item: item[0]["id"])

    counts = {key: len(value) for key, value in groups.items()}
    total = sum(counts.values())
    report_date = current_local.strftime("%d.%m.%Y")

    def format_deadline(deadline: datetime, group: str) -> str:
        local = deadline.astimezone()
        if group == "overdue":
            return f"просрочено: {local:%d.%m.%Y в %H:%M}"
        if group == "today":
            return f"сегодня в {local:%H:%M}"
        if local.date() == today + timedelta(days=1):
            return f"завтра в {local:%H:%M}"
        return local.strftime("%d.%m в %H:%M")

    section_info = (
        ("overdue", "🔴 Просрочено"),
        ("today", "🟠 На сегодня"),
        ("next_week", "🟡 Ближайшие 7 дней"),
        ("no_deadline", "⚪ Без срока")
    )

    summary = (
        f"<b>☀️ UniFlow — план на {report_date}</b>\n"
        f"Активных задач: <b>{total}</b>\n"
        f"🔴 {counts['overdue']} просрочено  ·  "
        f"🟠 {counts['today']} сегодня  ·  "
        f"🟡 {counts['next_week']} за 7 дней  ·  "
        f"⚪ {counts['no_deadline']} без срока"
    )

    sections = []
    for key, heading in section_info:
        tasks = groups[key]
        if not tasks:
            continue

        lines = [f"<b>{heading} · {len(tasks)}</b>"]
        for index, (task, deadline) in enumerate(tasks, start=1):
            title = html.escape((task.get("title") or "Без названия").strip())
            course = html.escape((task.get("course") or "").strip())
            lines.append(f"{index}. <b>{title}</b>")

            details = []
            if course:
                details.append(course)
            if deadline is not None:
                details.append(format_deadline(deadline, key))
            if details:
                lines.append("   " + " · ".join(details))

        sections.append("\n".join(lines))

    if sections:
        body = "\n\n".join(sections)
        footer = "\n\n<i>Выполненные задачи в сводку не попадают.</i>"
    else:
        body = "Активных задач нет."
        footer = ""

    return {
        "success": True,
        "text": f"{summary}\n\n{body}{footer}",
        "counts": counts,
        "total": total
    }

