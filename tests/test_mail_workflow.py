import json
import os
from email.message import EmailMessage
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from icalendar import Calendar

from uniflow import mail_state as state
from uniflow import qternel_server as server


class Inbox:
    def __init__(self):
        self.messages = {}
        self.validity = 1

    def response(self, name):
        number = self.validity if name == "UIDVALIDITY" else max(self.messages, default=0) + 1
        return name, [str(number).encode()]

    def uid(self, method, *args):
        if method == "search":
            return "OK", [" ".join(map(str, self.messages)).encode()]
        return "OK", [(b"", self.messages[int(args[0])])]

    def add(self, sender="author@example.org", text="Встреча", **headers):
        uid = len(self.messages) + 1
        msg = EmailMessage()
        msg["From"] = sender
        msg["Subject"] = "Встреча"
        headers.setdefault("Message-ID", f"<{uid}@example.org>")
        for key, value in headers.items():
            msg[key] = value
        msg.set_content(text)
        self.messages[uid] = msg.as_bytes()
        return str(uid)


class Workflow(TestCase):
    def setUp(self):
        self.enterContext(patch("uniflow.event_dates.now", return_value=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(state, "DB", Path(tmp) / "mail.db"))
        self.enterContext(patch.dict(os.environ, MAIL_USERNAME="bot@example.org",
                                     MAIL_PASSWORD="test", MAIL_SMTP_PORT="465"))
        self.box = Inbox()
        self.enterContext(patch("uniflow.mail_state.inbox")).return_value.__enter__.return_value = self.box
        self.send = self.enterContext(patch("uniflow.qternel_server.smtplib.SMTP_SSL")).return_value.send_message
        self.box.add()
        self.assertFalse(state.scan())

    def get(self):
        return json.loads(server.email_get_new_messages.fn())

    def receive(self, **kwargs):
        uid = self.box.add(**kwargs)
        self.assertTrue(state.scan())
        row, = self.get()
        self.assertEqual(row["uid"], uid)
        return row

    def reply(self, row):
        task = server.CalendarTask(source_message_id=row["source_message_id"], title="Встреча",
                                   event_start_at="2027-01-15T14:00:00+03:00")
        return server.email_reply_with_ics.fn(row["uid"], task)

    def test_thread(self):
        first = self.receive(**{"Reply-To": "other@example.org"})
        server.email_request_clarification.fn(first["uid"], ["time", "timezone"])
        sent = self.send.call_args.args[0]
        self.assertEqual(sent["To"], "author@example.org")
        self.assertEqual(sent["In-Reply-To"], "<2@example.org>")
        self.assertEqual(sent["Auto-Submitted"], "auto-replied")
        self.assertFalse(state.scan())
        second = self.receive(text="В 14:00 МСК", **{"In-Reply-To": sent["Message-ID"]})
        self.assertEqual(second["source_message_id"], first["source_message_id"])
        self.assertEqual(second["clarifications"], 1)
        self.assertIn("В 14:00", second["messages"][-1]["body"])
        self.reply(second)
        sent = self.send.call_args.args[0]
        self.assertEqual(sent["In-Reply-To"], "<3@example.org>")
        self.assertIn("<2@example.org>", sent["References"])
        attachment, = sent.iter_attachments()
        event, = Calendar.from_ical(attachment.get_payload(decode=True)).walk("VEVENT")
        self.assertEqual(event["SUMMARY"], "Встреча")
        with self.assertRaises(ValueError):
            self.reply(second)
        self.assertFalse(state.scan())
        self.assertEqual(self.send.call_count, 2)

    def test_limit(self):
        headers = {}
        for i in range(4):
            row = self.receive(**headers)
            self.assertEqual(row["clarifications"], i)
            result = json.loads(server.email_request_clarification.fn(row["uid"], ["date"]))
            headers = {"References": str(self.send.call_args.args[0]["Message-ID"])}
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.send.call_count, 3)

    def test_skip(self):
        self.box.add("bot@example.org")
        self.box.add("no-reply@example.org")
        self.box.add(**{"List-Id": "list"})
        self.box.add(**{"X-Spam-Flag": "YES"})
        self.box.add(**{"Auto-Submitted": "auto-replied"})
        self.assertTrue(state.scan())
        self.assertEqual(self.get(), [])
        row = self.receive()
        server.email_mark_processed.fn(row["uid"])
        self.box.add(**{"Message-ID": f"<{row['uid']}@example.org>"})
        state.scan()
        self.assertEqual(self.get(), [])
        self.send.assert_not_called()

    def test_other_sender_cannot_read_thread(self):
        first = self.receive()
        server.email_request_clarification.fn(first["uid"], ["time"])
        second = self.receive(sender="other@example.org", **{"In-Reply-To": "<2@example.org>"})
        self.assertEqual(len(second["messages"]), 1)
        self.assertNotEqual(first["source_message_id"], second["source_message_id"])

    def test_resume_and_reset(self):
        for _ in range(27):
            self.box.add()
        self.assertTrue(state.scan())
        self.assertTrue(state.scan())
        with state.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mail").fetchone()[0], 27)
        self.assertEqual(self.get()[0]["uid"], "2")
        self.box.validity += 1
        self.assertFalse(state.scan())
        self.assertEqual(self.get(), [])

    def test_smtp_unknown_result(self):
        row = self.receive()
        self.send.side_effect = TimeoutError()
        with self.assertRaises(RuntimeError):
            self.reply(row)
        self.assertFalse(state.scan())
        with self.assertRaises(ValueError):
            self.reply(row)
        self.send.assert_called_once()


    def test_complete_after_third_question(self):
        headers = {}
        for _ in range(3):
            row = self.receive(**headers)
            server.email_request_clarification.fn(row["uid"], ["date"])
            headers = {"In-Reply-To": str(self.send.call_args.args[0]["Message-ID"])}
        row = self.receive(**headers)
        self.assertTrue(json.loads(self.reply(row))["sent"])
        self.assertEqual(self.send.call_count, 4)

    def test_closed_thread(self):
        first = self.receive()
        self.reply(first)
        row = self.receive(**{"In-Reply-To": str(self.send.call_args.args[0]["Message-ID"])})
        self.assertTrue(row["closed"])
        self.assertFalse(json.loads(self.reply(row))["sent"])
        self.send.assert_called_once()

    def test_large_attachment(self):
        msg = EmailMessage()
        msg["From"] = "student@example.org"
        msg.set_content("Консультация 15 января 2027 в 14:00 МСК")
        msg.add_attachment(b"x" * 300000, maintype="application", subtype="octet-stream")
        self.box.messages[2] = msg.as_bytes()[:262145]
        self.assertTrue(state.scan())
        self.assertIn("Консультация", self.get()[0]["messages"][0]["body"])

    def submit(self, row, **changes):
        task = {"title": "Защита работы", "event_start_at": "2027-01-15T14:00:00+03:00"}
        return json.loads(server.email_reply_with_ics.fn(row["uid"], task | changes))

    def test_duplicate_new_thread(self):
        self.submit(self.receive())
        result = self.submit(self.receive(), title="  ЗАЩИТА   работы ", event_start_at="2027-01-15T11:00:00Z")
        self.assertEqual(result["status"], "duplicate")
        msg = self.send.call_args.args[0]
        self.assertIn("уже создано", msg.get_content())
        self.assertEqual(list(msg.iter_attachments()), [])
        self.assertFalse(state.scan())
        self.assertEqual(self.submit(self.receive(sender="new@example.org"))["status"], "completed")
        self.assertEqual(self.submit(self.receive(), title="Другая работа")["status"], "completed")
        self.assertEqual(self.submit(self.receive(), event_start_at="2027-01-15T12:00:00Z")["status"], "completed")

    def test_mail_deadline_only_creates_calendar_entry(self):
        deadline = "2027-01-16T09:30:00+03:00"
        result = self.submit(self.receive(), event_start_at=None, deadline_at=deadline)
        self.assertEqual(result["status"], "completed")
        attachment, = self.send.call_args.args[0].iter_attachments()
        event, = Calendar.from_ical(attachment.get_payload(decode=True)).walk("VEVENT")
        self.assertIn("Дедлайн", event["SUMMARY"])
        self.assertEqual(self.submit(self.receive(), event_start_at=None,
                                     deadline_at=deadline)["status"], "duplicate")
        with state.transaction() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='deadline_outbox'").fetchone())

    def test_partial_duplicate(self):
        self.submit(self.receive())
        result = self.submit(self.receive(), deadline_at="2027-01-15T11:00:00Z")
        self.assertEqual(result["duplicates"], 1)
        msg = self.send.call_args.args[0]
        self.assertIn("Дедлайн: 15.01.2027 14:00 МСК", msg.get_body().get_content())
        self.assertNotIn("Событие:", msg.get_body().get_content())
        attachment, = msg.iter_attachments()
        event, = Calendar.from_ical(attachment.get_payload(decode=True)).walk("VEVENT")
        self.assertIn("Дедлайн", event["SUMMARY"])
        self.assertIn("уже создано", msg.get_body().get_content())

    def test_concurrent_claim(self):
        row = self.receive()
        # Simulate a second worker after the first committed but before SMTP returned.
        def competing_send(message):
            second = self.receive()
            self.assertEqual(self.submit(second)["status"], "busy")
        self.send.side_effect = competing_send
        self.submit(row)
        self.send.assert_called_once()
        self.send.side_effect = None
        self.assertEqual(self.submit(self.get()[0])["status"], "duplicate")

    def test_uncertain_previous_smtp(self):
        self.send.side_effect = TimeoutError()
        with self.assertRaises(RuntimeError):
            self.submit(self.receive())
        self.assertEqual(self.submit(self.receive())["code"], "unknown_delivery")
        self.send.assert_called_once()

    def test_structured_errors(self):
        row = self.receive()
        for changes, code in [
            ({"event_start_at": "2025-02-01T12:00:00Z"}, "past_date"),
            ({"event_start_at": "2027-02-31T10:00:00Z"}, "invalid_date"),
            ({"event_end_at": "2027-01-15T11:00:00Z"}, "invalid_interval"),
            ({"title": "   "}, "missing_title"),
        ]:
            self.assertEqual(self.submit(row, **changes)["code"], code)
        self.assertEqual(self.submit(row, task_type="unexpected")["status"], "invalid_task")
        self.send.assert_not_called()
        self.assertTrue(state.scan())

    def test_mcp_dates_and_reply(self):
        import asyncio
        from fastmcp import Client
        row = self.receive(Date="Sun, 20 Dec 2026 13:00:00 +0300")

        async def call():
            async with Client(server.mcp) as client:
                result = await client.call_tool("email_resolve_date", {
                    "uid": row["uid"], "day": "15.01", "clock": "14:00"})
                iso = json.loads(result.content[0].text)["iso"]
                self.assertEqual(iso, "2027-01-15T14:00:00+03:00")
                result = await client.call_tool("email_reply_with_ics", {
                    "uid": row["uid"], "task": {"title": "Зачёт", "event_start_at": iso}})
                self.assertTrue(json.loads(result.content[0].text)["sent"])

        with patch.dict(os.environ, APP_TIMEZONE="Europe/Moscow"):
            asyncio.run(call())

    def test_interrupted_send_does_not_block_queue(self):
        self.submit(self.receive())
        with state.transaction() as db:
            db.execute("UPDATE mail SET status='sending'")
            db.execute("UPDATE calendar_entries SET reserved_at=unixepoch()-301")
        result = self.submit(self.receive())
        self.assertEqual(result["code"], "unknown_delivery")
        self.send.assert_called_once()
        self.assertEqual(self.submit(self.receive(), title="Ещё одно событие")["status"], "completed")
