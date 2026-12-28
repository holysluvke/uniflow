"""MCP-сервер над правилами CLIPS."""
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, TypedDict

import clips
from mcp.server.mcpserver import MCPServer

RULES = str(Path(__file__).with_name("rules.clp"))
sessions: dict[str, list[str]] = {}  # студент -> его доводы по порядку


class Task(TypedDict):
    title: str
    kind: Literal["lab", "exam", "project", "other"]
    due: str  # ГГГГ-ММ-ДД


class Event(TypedDict):
    title: str
    start: str  # ГГГГ-ММ-ДДTЧЧ:ММ
    minutes: int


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


def classify(tasks: list[Task]) -> list[dict]:
    """Срочность дедлайнов, причина и когда начинать. Передавать все открытые сразу."""
    environment = engine()
    for number, task in enumerate(tasks):
        days = (date.fromisoformat(task["due"]) - date.today()).days
        add(environment, "deadline", id=number, kind=clips.Symbol(task["kind"]), days=days)
    environment.run()
    prepare = {str(f["name"]): f["prepare"] for f in found(environment, "category")}
    verdicts = {f["id"]: f for f in found(environment, "verdict")}
    return [
        {**task,
         "level": str(verdicts[n]["level"]),
         "reason": verdicts[n]["reason"],
         "start_by": str(date.fromisoformat(task["due"]) - timedelta(days=prepare[task["kind"]]))}
        for n, task in enumerate(tasks)
    ]


def check_conflicts(events: list[Event]) -> list[list[str]]:
    """Найти пары событий, пересекающихся по времени."""
    environment = engine()
    for number, event in enumerate(events):
        start = int(datetime.fromisoformat(event["start"]).timestamp() // 60)
        add(environment, "event", id=number, start=start, end=start + event["minutes"])
    environment.run()
    return [[events[f["first"]]["title"], events[f["second"]]["title"]]
            for f in found(environment, "conflict")]


def react(student: str, argument: Literal["sick", "done", "promise", "beg", "unclear"],
          missed_percent: int, overdue: int) -> dict:
    """Реакция виртуального преподавателя на один довод студента.
    sick: болел; done: всё сделал; promise: обещает; beg: просит; unclear: остальное."""
    history = sessions.setdefault(student, [])
    history.append(argument)
    environment = engine()
    add(environment, "student", missed=missed_percent, overdue=overdue)
    for step, kind in enumerate(history, start=1):
        add(environment, "argument", step=step, type=clips.Symbol(kind))
    environment.run()
    reply = found(environment, "reply")[0]
    finished = str(reply["finished"]) == "TRUE"
    result = {
        "phrase": reply["phrase"],  # пусто, если зачтено
        "accepted": str(reply["accepted"]) == "TRUE",
        "finished": finished,
        "rule": str(reply["rule"]),
        "score": environment.eval("(total)"),
        "need": environment.eval(f"(need {int(overdue)})"),
        "attempt": len(history),
    }
    if finished:
        del sessions[student]
    return result


def register(mcp: MCPServer) -> None:
    for tool in (classify, check_conflicts, react):
        mcp.tool()(tool)


if __name__ == "__main__":
    server = MCPServer("rules")
    register(server)
    server.run()
