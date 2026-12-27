from datetime import datetime, timezone
import database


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
