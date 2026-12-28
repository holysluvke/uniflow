"""Hermes cron entry points. No model or cross-server connection is required."""
import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


async def run(job):
    if job not in ("process_deadlines", "send_daily_digest"):
        raise ValueError("Неизвестное задание")
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    keys = ("APP_TIMEZONE", "TELEGRAM_BOT_TOKEN", "TELEGRAM_HOME_CHANNEL", "TELEGRAM_ALLOWED_USERS")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    transport = StdioTransport(command=sys.executable, args=["mcp/server.py", "--scheduler"], cwd=str(ROOT), env=env)
    async with Client(transport, timeout=300) as client:
        result = await client.call_tool(job, {})
        if not result.data.get("success"):
            raise RuntimeError("Ошибка отправки уведомления UniFlow")


if __name__ == "__main__":
    load_dotenv(Path.home() / ".hermes/.env", override=True, interpolate=False)
    if sys.argv[1:] not in (["process_deadlines"], ["send_daily_digest"]):
        raise SystemExit("Неизвестное задание")
    asyncio.run(run(sys.argv[1]))
