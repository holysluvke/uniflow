"""Offline integration check. Run with the Python interpreter of the configured Hermes."""
import asyncio
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from hermes_cli.env_loader import load_hermes_dotenv
from hermes_cli.plugins import discover_plugins
from hermes_cli.lifecycle import ainvoke_hook
from gateway.config import Platform, load_gateway_config
from gateway.platforms.base import MessageEvent
from gateway.session import SessionSource


async def check(tmp):
    load_hermes_dotenv()
    discover_plugins()
    plugin = sys.modules["hermes_plugins.uniflow_public"]
    from hermes_cli.commands_platforms import telegram_menu_commands, telegram_menu_max_commands
    menu, _ = telegram_menu_commands(telegram_menu_max_commands())
    assert menu == list(plugin.MENU.items()), menu
    from plugins.platforms.telegram.adapter import TelegramAdapter
    config = load_gateway_config(strict=True)
    assert config.get_unauthorized_dm_behavior(Platform.TELEGRAM) == "decline"
    adapter = TelegramAdapter(config.platforms[Platform.TELEGRAM])
    adapter.gateway_runner = SimpleNamespace(
        _get_unauthorized_dm_behavior=lambda platform, **kw: config.get_unauthorized_dm_behavior(platform))
    message = SimpleNamespace(from_user=SimpleNamespace(id=222, is_bot=False),
                              chat=SimpleNamespace(id=222, type="private"))
    assert adapter._is_user_authorized_from_message(message)
    project = Path(__file__).resolve().parents[1]
    for folder in ("src", "mcp", "uniflow"):
        shutil.copytree(project / folder, tmp / folder, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp / "venv").symlink_to(project / "venv")
    plugin.ROOT = tmp
    plugin.db.DB_DIR = tmp / "data"
    plugin.db.DB_PATH = tmp / "data/uniflow.db"
    plugin.db.init_database()
    send = AsyncMock()
    gateway = SimpleNamespace(_delivery_adapter_for=lambda _: SimpleNamespace(send=send))

    async def dispatch(uid, text, chat=None):
        source = SessionSource(platform=Platform.TELEGRAM, chat_id=str(chat or uid), user_id=str(uid))
        event = MessageEvent(text=text, source=source)
        return await ainvoke_hook("pre_gateway_dispatch", event=event, gateway=gateway, session_store=None)

    def fake(messages, tools):
        assert {t["function"]["name"] for t in tools} == plugin.PUBLIC
        assert messages[-1]["role"] == "user"
        fn = SimpleNamespace(name="add_task", arguments='{"title":"private-test","deadline_at":"2099-02-01T10:00:00+03:00"}')
        msg = SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="1", function=fn)])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    with patch("dotenv.dotenv_values", return_value={"TELEGRAM_HOME_CHANNEL":"111", "TELEGRAM_BOT_TOKEN":"mock"}), \
            patch.object(plugin, "generate", fake):
        assert plugin.SKIP in await dispatch(222, "добавь задачу")
        assert "Задача добавлена." in send.call_args.args[1]
        assert "Начать до 31.01.2099" in send.call_args.args[1]
        assert plugin.SKIP in await dispatch(333, "/tasks")
        assert "Задач нет" in send.call_args.args[1]
        await dispatch(222, "/tasks")
        assert "private-test" in send.call_args.args[1]
        await dispatch(222, "/mytasks")
        assert "private-test" in send.call_args.args[1]
        await dispatch(222, "/addtask")
        assert "Напишите" in send.call_args.args[1]
        await dispatch(222, "/done")
        assert "/done 5" in send.call_args.args[1]
        await dispatch(222, "/notify_off")
        assert not plugin.db.subscriber(222)["notifications"]
        await dispatch(222, "/notify_on")
        assert plugin.db.subscriber(222)["notifications"]
        await dispatch(222, "/stop")
        assert not plugin.db.subscriber(222)["notifications"]
        await dispatch(222, "/start")
        assert plugin.db.subscriber(222)["notifications"]
        assert plugin.SKIP in await dispatch(333, "/login")
        assert plugin.SKIP in await dispatch(333, "spoof", chat=111)
        assert not plugin.db.subscriber(111)
        assert plugin.SKIP not in await dispatch(111, "owner")
        assert plugin.db.subscriber(111)
        assert not plugin.db.select_tasks(111)
        assert plugin.SKIP not in await dispatch(111, "проверь письма с дедлайнами")
        assert plugin.SKIP in await dispatch(111, "добавь задачу")
        assert "Начать до 31.01.2099" in send.call_args.args[1]
    print("Hermes dispatch, stdio MCP, commands and isolation OK")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        asyncio.run(check(Path(folder)))
