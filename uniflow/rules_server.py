"""MCP-сервер над правилами CLIPS."""
from typing import Literal

import clips
from fastmcp import FastMCP

from .priority import add, check_conflicts, classify, engine, found

sessions: dict[str, list[str]] = {}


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


def register(mcp: FastMCP) -> None:
    for tool in (classify, check_conflicts, react):
        mcp.tool()(tool)


if __name__ == "__main__":
    server = FastMCP("rules")
    register(server)
    server.run()
