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
    import httpx
    from openai import APITimeoutError
    runtime = dict(provider="custom", api_mode="chat_completions",
                   base_url="https://polza.ai/api/v1", api_key="mock")
    with patch("hermes_cli.runtime_provider.resolve_runtime_provider", return_value=runtime), \
            patch("openai.OpenAI") as api:
        plugin.polza_client.cache_clear()
        create = api.return_value.chat.completions.create
        error = APITimeoutError(request=httpx.Request("POST", "https://example.org"))
        error.__cause__ = httpx.ConnectTimeout("test")
        create.side_effect = [error, error, "ok"]
        assert plugin.generate([], []) == "ok" and create.call_count == 3
        error.__cause__ = httpx.ReadTimeout("test")
        create.side_effect = error
        try:
            plugin.generate([], [])
        except APITimeoutError:
            assert create.call_count == 4
        else:
            raise AssertionError("unexpected retry after read timeout")
        assert api.call_count == 1
        plugin.polza_client.cache_clear()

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
        assert {t["function"]["name"] for t in tools} == {"add_task"}
        assert len(messages) == 2
        assert messages[-1]["role"] == "user"
        fn = SimpleNamespace(name="add_task", arguments='{"title":"private-test","deadline_at":"2099-02-01T10:00:00+03:00"}')
        msg = SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="1", function=fn)])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    with patch("dotenv.dotenv_values", return_value={"TELEGRAM_HOME_CHANNEL":"111", "TELEGRAM_BOT_TOKEN":"mock"}), \
            patch.object(plugin, "generate", fake):
        assert plugin.SKIP in await dispatch(222, "добавь задачу")
        assert "Задача добавлена." in send.call_args.args[1]
        assert "Начать до 31.01.2099" in send.call_args.args[1]
        await dispatch(222, "/done 1")
        assert plugin.db.select_task(222, 1)["status"] == "done"
        with patch.object(plugin.LOG, "info") as log:
            await dispatch(222, "Добавь лабораторную по физике на завтра к 17:00")
            assert [r["status"] for r in plugin.db.select_tasks(222)] == ["pending", "done"]
            assert "Задача добавлена" in send.call_args.args[1]
            assert "add_task" in str(log.call_args) and "private-test" not in str(log.call_args)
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
        other = plugin.db.subscriber(333)["history"]
        assert plugin.db.subscriber(222)["history"] != "[]"
        await dispatch(222, "/reset")
        assert plugin.db.subscriber(222)["history"] == "[]"
        assert plugin.db.subscriber(333)["history"] == other
        assert plugin.db.subscriber(222)["notifications"]
        assert len(plugin.db.select_tasks(222)) == 2
        assert plugin.SKIP in await dispatch(333, "/login")
        assert plugin.SKIP in await dispatch(333, "spoof", chat=111)
        assert not plugin.db.subscriber(111)
        assert plugin.SKIP not in await dispatch(111, "owner")
        assert plugin.SKIP not in await dispatch(111, "Отправь ICS на student@example.org")
        assert plugin.db.subscriber(111)
        assert not plugin.db.select_tasks(111)
        assert plugin.SKIP not in await dispatch(111, "проверь письма с дедлайнами")
        assert plugin.SKIP in await dispatch(111, "добавь задачу")
        assert "Начать до 31.01.2099" in send.call_args.args[1]
        with patch.object(plugin, "generate", side_effect=TimeoutError) as model:
            await dispatch(111, "утренняя сводка")
            model.assert_called_once()
            assert "private-test" in send.call_args.args[1]
            await dispatch(333, "/digest")
            model.assert_called_once()
            assert "Активных задач нет" in send.call_args.args[1]
        history = plugin.db.subscriber(222)["history"]
        await dispatch(222, "/clear_tasks")
        confirm = send.call_args.args[1].splitlines()[-1]
        assert confirm.startswith("/clear_tasks ")
        await dispatch(111, confirm)
        assert len(plugin.db.select_tasks(111)) == 1
        assert len(plugin.db.select_tasks(222)) == 2
        await dispatch(222, confirm)
        assert "Удалено задач: 2" in send.call_args.args[1]
        assert not plugin.db.select_tasks(222)
        assert plugin.db.subscriber(222)["history"] == history
        assert plugin.db.subscriber(222)["notifications"]
        plugin.db.insert_task(222, "new", "", "", None, "2026-01-01")
        await dispatch(222, confirm)
        assert plugin.db.select_task(222, 1)["title"] == "new"
        await dispatch(222, "/clear_tasks")
        code, _, snapshot = plugin.PENDING_CLEAR[222]
        plugin.PENDING_CLEAR[222] = (code, 0, snapshot)
        await dispatch(222, "/clear_tasks " + code)
        assert len(plugin.db.select_tasks(222)) == 1
    specs = [SimpleNamespace(name=n, description="", input_schema={}) for n in plugin.PUBLIC]
    client = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=specs)),
                             call_tool=AsyncMock(return_value=SimpleNamespace(content=[])))
    def response(*names):
        calls = [SimpleNamespace(function=SimpleNamespace(name=n, arguments='{"task_id":2}')) for n in names]
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls))])
    with patch.object(plugin, "generate") as model:
        for text, names in [("Добавь лабораторную", ("get_task",)),
                            ("Добавь задачу", ("add_task", "complete_task")),
                            ("Не завершай задачу 2", ("complete_task",)),
                            ("Оцени без сохранения лабораторную и экзамен", ("add_task",))]:
            model.return_value = response(*names)
            await plugin.answer(client, text, [])
            client.call_tool.assert_not_called()
        assert [t["function"]["name"] for t in model.call_args.args[1]] == ["classify"]
        await plugin.answer(client, "Заверши задачу №2", [])
        client.call_tool.assert_awaited_once_with("complete_task", {"task_id": 2})
    print("Hermes dispatch, stdio MCP, commands and isolation OK")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        asyncio.run(check(Path(folder)))
