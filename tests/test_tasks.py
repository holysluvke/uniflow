import importlib.util
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from fastmcp import Client


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("uniflow_tasks", ROOT / "mcp/server.py")
server = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", sys.path.copy()):
    spec.loader.exec_module(server)


class TaskServerTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(server.database, "DB_DIR", tmp))
        self.enterContext(patch.object(server.database, "DB_PATH", tmp / "tasks.db"))
        server.database.init_database()
        self.enterContext(patch.object(server, "TELEGRAM_CHAT_ID", "101"))
        self.owner = server.FastMCP("test-owner")
        server.bind_tasks(self.owner, 101)
        self.owner.add_tool(server.send_message)
        server.bind_notifications(self.owner)
        self.client = await self.enterAsyncContext(Client(self.owner))

    async def call(self, name, **args):
        result = await self.client.call_tool(name, args)
        return json.loads(result.content[0].text)

    async def test_clear_only_confirmed_personal_tasks(self):
        db = server.database
        for user in (101, 202):
            db.register(user, False)
            server.service.add_task(user, "test")
            db.record_task_reminder(user, 1, "overdue", "2026-01-01")
        snapshot = db.task_snapshot(101)
        server.service.complete_task(101, 1)
        server.service.add_task(101, "new")
        self.assertIsNone(db.clear_tasks(101, snapshot))
        self.assertEqual(len(db.select_tasks(101)), 2)
        self.assertEqual(db.clear_tasks(101, db.task_snapshot(101)), 2)
        self.assertFalse(db.subscriber(101)["notifications"])
        self.assertEqual(db.select_tasks(101), [])
        self.assertEqual(len(db.select_tasks(202)), 1)
        self.assertTrue(db.has_task_reminder(202, 1, "overdue"))
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM task_reminders").fetchone()[0], 1)
        self.assertEqual(server.service.add_task(101, "next")["task_id"], 1)
        self.assertIsNone(db.clear_tasks(101, snapshot))

    async def test_personal_numbers(self):
        db = server.database
        for owner in (101, 202):
            db.register(owner)
        for owner, number in [(101, 1), (101, 2), (101, 3), (202, 1), (101, 4), (202, 2)]:
            result = server.service.add_task(owner, f"test-{owner}-{number}")
            self.assertEqual(result["task_id"], number)
            self.assertIn(f"№{number} · test-{owner}-{number}", result["message"])
        guest = await self.enterAsyncContext(Client(server.private_server(202)))
        self.assertEqual((await guest.call_tool("get_task", {"task_id": 1})).data["title"], "test-202-1")
        self.assertFalse((await guest.call_tool("complete_task", {"task_id": 4})).data["success"])
        await guest.call_tool("complete_task", {"task_id": 1})
        self.assertEqual(db.select_task(101, 1)["status"], "pending")
        self.assertEqual(db.select_task(202, 1)["status"], "done")
        self.assertIn("№2 · test-202-2", (await guest.call_tool("get_daily_digest", {})).data["message"])
        self.assertEqual(server.service.add_task(202, "next")["task_id"], 3)

    async def test_personal_number_migration(self):
        db = server.database
        for owner in (101, 202):
            db.register(owner)
        with db.get_connection() as conn:
            conn.execute("DROP INDEX tasks_personal_number")
            conn.execute("ALTER TABLE tasks DROP COLUMN task_number")
            conn.executemany("""INSERT INTO tasks(id,telegram_user_id,title,created_at)
                VALUES(?,?,'test','2026-01-01')""", [(2,101),(5,202),(9,101)])
            conn.execute("INSERT INTO task_reminders VALUES(5,'overdue','2026-01-02')")
        db.init_database()
        db.init_database()
        self.assertEqual([r["id"] for r in db.select_tasks(101)], [2, 1])
        self.assertTrue(db.has_task_reminder(202, 1, "overdue"))
        self.assertFalse(db.has_task_reminder(101, 1, "overdue"))
        self.assertTrue(db.record_task_reminder(101, 1, "overdue", "2026-01-02"))
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT task_id FROM task_reminders ORDER BY task_id").fetchall()[0][0], 2)

    async def test_personal_priority(self):
        from datetime import datetime, timedelta
        due = (datetime.now(server.service.LOCAL_ZONE) + timedelta(days=3)).isoformat()
        args = dict(title="Отчёт", deadline_at=due)
        key = (await self.call("add_task", **args))["task_id"]
        server.database.register(202)
        for _ in range(2):
            server.service.add_task(202, **args)
        self.assertEqual((await self.call("get_task", task_id=key))["priority"], "normal")
        await self.call("add_task", **args)
        last = await self.call("add_task", **args)
        self.assertTrue(last["classification"]["overload_detected"])
        self.assertEqual(server.database.select_task(101, key)["priority"], "high")
        self.assertIn("Рядом ещё минимум два дедлайна", server.service.build_daily_digest(101)["text"])
        await self.call("complete_task", task_id=last["task_id"])
        self.assertEqual(server.database.select_task(101, key)["priority"], "normal")

    async def test_lifecycle(self):
        invalid = await self.call("add_task", title="A", deadline_at="2028-01-05T10:00")
        self.assertFalse(invalid["success"])
        created = await self.call("add_task", title="A", deadline_at=None)
        key = created["task_id"]
        self.assertIsNone((await self.call("get_task", task_id=key))["deadline_at"])
        self.assertTrue((await self.call("complete_task", task_id=key))["success"])
        self.assertEqual((await self.call("get_task", task_id=key))["status"], "done")
        result = await self.client.call_tool("list_tasks", {"status": "done"})
        self.assertIn("title", result.content[0].text)

    async def test_no_mail_import(self):
        names = {tool.name for tool in await self.client.list_tools()}
        self.assertNotIn("save_email_tasks", names)
        self.assertIn("add_task", names)

    async def test_reminders(self):
        await self.call("add_task", title="C", deadline_at="2020-01-01T09:00:00+03:00")
        with patch.object(server, "_send_telegram_message", return_value={"success": True}) as send:
            for count in (1, 0):
                result = await self.call("process_deadlines")
                self.assertEqual(result["notifications_sent"], count)
            send.assert_called_once()
            self.assertTrue((await self.call("send_daily_digest"))["success"])

    async def test_no_arbitrary_recipient(self):
        with patch.object(server, "TELEGRAM_BOT_TOKEN", "fake"), \
                patch.dict(server.os.environ, TELEGRAM_ALLOWED_USERS="123"), \
                patch.object(server.requests, "post") as send:
            result = await self.call("send_message", text="test", chat_id="456")
            self.assertFalse(result["success"])
            send.assert_not_called()

    async def test_cron_rejects_import(self):
        from scripts.task_jobs import run
        with self.assertRaises(ValueError):
            await run("import")
        self.assertEqual(server.database.select_tasks(101), [])

    async def test_private_scope(self):
        server.database.register(202)
        guest = await self.enterAsyncContext(Client(server.private_server(202)))
        names = {t.name for t in await guest.list_tools()}
        self.assertEqual(names, {"get_daily_digest", "add_task", "get_task", "list_tasks", "complete_task", "calendar_send_ics", "classify", "check_conflicts"})
        key = (await self.call("add_task", title="secret"))["task_id"]
        for name in ("get_task", "complete_task"):
            result = await guest.call_tool(name, {"task_id": key})
            self.assertFalse(result.data["success"])
        self.assertEqual((await self.call("get_task", task_id=key))["status"], "pending")
        await guest.call_tool("add_task", {"title": "guest"})
        self.assertEqual([t["title"] for t in server.database.select_tasks(202)], ["guest"])
        digest = await guest.call_tool("get_daily_digest", {})
        self.assertIn("guest", digest.data["message"])
        self.assertNotIn("secret", digest.data["message"])
        self.assertIsNone(server.database.subscriber(202)["last_digest"])
        forged = await guest.call_tool("list_tasks", {"user": 101}, raise_on_error=False)
        self.assertTrue(forged.is_error)
        with patch("uniflow.qternel_server._send_calendar_document") as send:
            args = {"task": {"title": "event", "deadline_at": "2099-03-02T13:00:00+03:00"}}
            forged = await guest.call_tool("calendar_send_ics", dict(args, to="101"), raise_on_error=False)
            self.assertTrue(forged.is_error)
            send.assert_not_called()
            await guest.call_tool("calendar_send_ics", args)
            self.assertEqual(send.call_args.args[0], "202")

    async def test_personal_delivery(self):
        for uid in (101, 202, 303, 404):
            server.database.register(uid)
        for uid in (101, 202, 404):
            server.service.add_task(uid, f"task-{uid}", deadline_at="2020-01-01T04:00:00Z")
        server.database.register(404, False)
        server.database.register(404)
        with patch.object(server, "_send_telegram_message", return_value={"success": True}) as send:
            for digest, expected in [(False, {"101","202"}), (True, {"101","202","303"})]:
                server.dispatch(everyone=True, digest=digest)
                server.dispatch(everyone=True, digest=digest)
                self.assertEqual(send.call_count, len(expected))
                self.assertEqual({c.args[1] for c in send.call_args_list}, expected)
                for c in send.call_args_list:
                    text, chat = c.args
                    if chat == "303":
                        self.assertIn("Активных задач нет", text)
                    else:
                        self.assertIn("task-" + chat, text)
                    for other in {"101","202","404"} - {chat}:
                        self.assertNotIn("task-" + other, text)
                send.reset_mock()
            server.database.register(404, True)
            server.dispatch(everyone=True)
            self.assertEqual(send.call_args.args[1], "404")

    async def test_migration_only_once(self):
        db = server.database
        with db.get_connection() as conn:
            conn.execute("DROP TABLE task_reminders")
            conn.execute("DROP TABLE tasks")
            conn.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO tasks VALUES(1)")
        with self.assertRaises(RuntimeError):
            db.init_database()
        db.init_database(reset_legacy=True)
        await self.call("add_task", title="new")
        db.init_database(reset_legacy=True)
        self.assertEqual(len(db.select_tasks(101)), 1)

    async def test_far_deadline(self):
        await self.call("add_task", title="Позже", deadline_at="2099-03-02T13:00:00+03:00")
        report = server.service.build_daily_digest(101)
        self.assertEqual(report["counts"]["later"], 1)
        self.assertNotIn("Активных задач нет", report["text"])
