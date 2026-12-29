"""MCP-сервер приоритетов и пересечений CLIPS."""
from fastmcp import FastMCP

from .priority import check_conflicts, classify


def register(mcp: FastMCP) -> None:
    for tool in (classify, check_conflicts):
        mcp.tool()(tool)


if __name__ == "__main__":
    server = FastMCP("rules")
    register(server)
    server.run()
