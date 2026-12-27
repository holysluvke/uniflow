import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastmcp import Client
from icalendar import Calendar

import qternel_server as server


TASK = {
    "source_message_id": "email_123",
    "title": "Защита, работа; 1",
    "course": "Теория автоматов",
    "description": "Первая строка\nBEGIN:VEVENT",
    "task_type": "laboratory",
    "status": "open",
    "event_start_at": "2026-12-26T14:00:00+03:00",
    "event_end_at": "2026-12-26T14:30:00+03:00",
    "deadline_at": "2026-12-25T23:59:00+03:00",
}


class CalendarTests(unittest.IsolatedAsyncioTestCase):
    async def test_create(self):
        with TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            async with Client(server.mcp) as client:
                result = await client.call_tool("calendar_create_ics", {"task": TASK})
            data = Path(json.loads(result.content[0].text)["path"]).read_bytes()
        event, deadline = Calendar.from_ical(data).walk("VEVENT")
        self.assertEqual(event["SUMMARY"], TASK["title"])
        self.assertEqual(event.start.isoformat(), "2026-12-26T11:00:00+00:00")
        self.assertEqual(event.end.isoformat(), "2026-12-26T11:30:00+00:00")
        self.assertEqual(deadline.start.isoformat(), "2026-12-25T20:59:00+00:00")
        self.assertNotEqual(event["UID"], deadline["UID"])

    def test_invalid(self):
        for change in [
            {"deadline_at": "2026-12-26T14:00:00"}, {"status": "bad"},
            {"event_end_at": TASK["event_start_at"]}, {"task_type": "bad"},
            {"event_start_at": None},
            {"deadline_at": None, "event_start_at": None, "event_end_at": None},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                server._calendar_bytes(server.CalendarTask(**(TASK | change)))

    @patch.dict(os.environ, TELEGRAM_ALLOWED_USERS="123", TELEGRAM_BOT_TOKEN="test")
    @patch("qternel_server.requests.post")
    def test_telegram(self, post):
        task = server.CalendarTask(deadline_at=TASK["deadline_at"])
        with self.assertRaises(ValueError):
            server.calendar_send_ics.fn(task, "telegram", "456")
        post.assert_not_called()
        post.return_value.json.return_value = {"ok": True, "result": {"message_id": 1}}
        server.calendar_send_ics.fn(task, "telegram", "123")
        data = post.call_args.kwargs["files"]["document"][1]
        self.assertEqual(len(Calendar.from_ical(data).walk("VEVENT")), 1)

    @patch.dict(os.environ, MAIL_USERNAME="a@example.org", MAIL_PASSWORD="test", MAIL_SMTP_PORT="465")
    @patch("qternel_server.smtplib.SMTP_SSL")
    def test_email(self, smtp):
        task = server.CalendarTask(event_start_at=TASK["event_start_at"], deadline_at=None)
        server.calendar_send_ics.fn(task, "email", "b@example.org")
        message = smtp.return_value.send_message.call_args.args[0]
        attachment, = message.iter_attachments()
        self.assertEqual(attachment.get_content_type(), "text/calendar")
        self.assertEqual(len(Calendar.from_ical(attachment.get_payload(decode=True)).walk("VEVENT")), 1)
