"""Shared CLIPS adapter. No server connections or user state."""
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import clips
from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator

MOSCOW = ZoneInfo("Europe/Moscow")
RULES = str(Path(__file__).with_name("rules.clp"))
TaskType = Literal["exam", "laboratory", "homework", "consultation", "other"]
PRIORITY = {"overdue": "critical", "urgent": "high", "soon": "normal", "normal": "low"}
LABEL = {"critical": "просрочено", "high": "срочно", "normal": "скоро", "low": "время есть"}


class CalendarTask(BaseModel):
    """Задача из docs/contracts.md. Неизвестные поля можно оставить null."""

    model_config = ConfigDict(extra="forbid")
    source_message_id: str | None = None
    title: str | None = None
    course: str | None = None
    task_type: TaskType | None = None
    description: str | None = None
    deadline_at: AwareDatetime | None = None
    event_start_at: AwareDatetime | None = None
    event_end_at: AwareDatetime | None = None
    status: Literal["open", "done"] | None = None

    @field_validator("deadline_at", "event_start_at", "event_end_at", mode="before")
    @classmethod
    def check_iso(cls, value: Any) -> Any:
        if value is not None and not isinstance(value, datetime):
            if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}[Tt ]", value):
                raise ValueError("Укажите дату и время в ISO 8601 с часовым поясом.")
        return value


def engine() -> clips.Environment:
    """Новое окружение на каждый вызов: старые факты не влияют на результат."""
    environment = clips.Environment()
    environment.load(RULES)
    environment.reset()  # загружает настройки из deffacts
    return environment


def add(environment, template: str, **slots):
    environment.find_template(template).assert_fact(**slots)


def found(environment, template: str) -> list:
    return [f for f in environment.facts() if f.template.name == template]


def category(task):
    if task.task_type == "laboratory":
        return "lab"
    if task.task_type == "exam":
        return "exam"
    if task.task_type in {"homework", "consultation"}:
        return "other"
    text = f"{task.title or ''} {task.course or ''}".lower()
    for kind, pattern in (("exam", r"\b(?:экзамен\w*|exam)\b"),
                          ("lab", r"\b(?:лаб(?:а|у|ы|оратор\w*)?|lab)\b"),
                          ("project", r"\b(?:проект\w*|project)\b")):
        if re.search(pattern, text):
            return kind
    return "other"


def evaluate(tasks: list[CalendarTask], now: datetime) -> list[dict]:
    current = now.astimezone(MOSCOW)
    env = engine()
    active = {}
    results = [dict(priority="low", matched_rules=[], reasons=[], overload_detected=False)
               for _ in tasks]
    for i, task in enumerate(tasks):
        if task.status == "done" or not task.deadline_at:
            continue
        due = task.deadline_at.astimezone(MOSCOW)
        days = (due.date() - current.date()).days
        kind = category(task)
        active[i] = (due, kind)
        add(env, "deadline", id=i, kind=clips.Symbol(kind), days=days,
            expired=clips.Symbol("TRUE" if due <= current else "FALSE"))
    env.run()
    prepare = {str(f["name"]): f["prepare"] for f in found(env, "category")}
    for fact in found(env, "verdict"):
        i = fact["id"]
        due, kind = active[i]
        overloaded = str(fact["overloaded"]) == "TRUE"
        level = str(fact["level"])
        reasons = [str(fact["reason"])]
        if level != "overdue":
            start = due.date() - timedelta(days=prepare[kind])
            reasons.append("Начать сегодня" if start <= current.date() else f"Начать до {start:%d.%m.%Y}")
        results[i] = dict(priority=PRIORITY[level], matched_rules=["soon", "overload"] if overloaded else [level],
                          reasons=reasons, overload_detected=overloaded)
    return results


def classify(tasks: list[CalendarTask]) -> list[dict]:
    """Срочность всех открытых дедлайнов одного пользователя в порядке входа. Даты ISO с зоной."""
    return evaluate(tasks, datetime.now(MOSCOW))


def check_conflicts(events: list[CalendarTask]) -> list[list[str]]:
    """Пары пересекающихся событий. Передай начало и конец каждого события с часовым поясом."""
    env = engine()
    for i, event in enumerate(events):
        start, end = event.event_start_at, event.event_end_at
        if not start or not end or end <= start:
            raise ValueError("Укажите начало и более позднее окончание каждого события.")
        add(env, "event", id=i, start=start.timestamp() / 60, end=end.timestamp() / 60)
    env.run()
    pairs = sorted((f["first"], f["second"]) for f in found(env, "conflict"))
    return [[events[i].title or f"Событие №{i+1}" for i in pair] for pair in pairs]


def explain(result):
    label = LABEL[result["priority"]]
    reasons = [r for r in result["reasons"] if r.lower() != label]
    return " · ".join([label, *reasons])


def calendar_summary(task, included=None):
    lines = []
    if task.event_start_at and (included is None or "event" in included):
        line = f"Событие: {task.event_start_at.astimezone(MOSCOW):%d.%m.%Y %H:%M}"
        if task.event_end_at:
            line += f" — {task.event_end_at.astimezone(MOSCOW):%d.%m.%Y %H:%M}"
        lines.append(line + " МСК")
    if task.deadline_at and (included is None or "deadline" in included):
        line = f"Дедлайн: {task.deadline_at.astimezone(MOSCOW):%d.%m.%Y %H:%M} МСК"
        lines.append(line + " · " + ("выполнено" if task.status == "done" else explain(classify([task])[0])))
    return "\n".join(lines)
