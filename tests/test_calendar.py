import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastmcp import Client
from icalendar import Calendar

from uniflow import qternel_server as server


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
    def setUp(self):
        self.enterContext(patch("uniflow.event_dates.now", return_value=datetime(2026, 1, 1, tzinfo=timezone.utc)))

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
    @patch("uniflow.qternel_server.requests.post")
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
    @patch("uniflow.qternel_server.smtplib.SMTP_SSL")
    def test_email(self, smtp):
        task = server.CalendarTask(event_start_at=TASK["event_start_at"], deadline_at=None)
        server.calendar_send_ics.fn(task, "email", "b@example.org")
        message = smtp.return_value.send_message.call_args.args[0]
        attachment, = message.iter_attachments()
        self.assertEqual(attachment.get_content_type(), "text/calendar")
        self.assertEqual(len(Calendar.from_ical(attachment.get_payload(decode=True)).walk("VEVENT")), 1)

    def test_date_fragments(self):
        from uniflow.event_dates import resolve
        header = "Sun, 20 Dec 2026 13:00:00 +0300"
        with patch.dict(os.environ, APP_TIMEZONE="Europe/Moscow"):
            for text, expected in [
                ("03/04/2027", "2027-04-03"), ("03-04-2027", "2027-04-03"),
                ("2027-04-03", "2027-04-03"), ("15.01", "2027-01-15"),
                ("20.12", "2026-12-20"), ("29.02", "2028-02-29"),
                ("завтра", "2026-12-21"), ("послезавтра", "2026-12-22"),
            ]:
                with self.subTest(text=text):
                    self.assertEqual(resolve(text, "14:00", None, header), expected + "T14:00:00+03:00")
            self.assertEqual(resolve("20.12", "12:00", None, header), "2027-12-20T12:00:00+03:00")
            self.assertEqual(resolve("20.12", "14:00", "+05:00", header), "2027-12-20T14:00:00+05:00")

    def test_date_errors(self):
        from uniflow.event_dates import DateIssue, resolve
        for day, clock, zone, code in [
            ("31.02.2027", "15:00", "UTC", "invalid_date"),
            ("10.12.2025", "15:00", "UTC", "past_date"),
            ("01.12.2027", "25:00", "UTC", "invalid_time"),
            ("01.12.2027", "15:00", "bad/zone", "invalid_timezone"),
            ("28.03.2027", "02:30", "Europe/Berlin", "ambiguous_time"),
            ("31.10.2027", "02:30", "Europe/Berlin", "ambiguous_time"),
            ("завтра", "15:00", "UTC", "invalid_date"),
        ]:
            with self.subTest(day=day, clock=clock), self.assertRaises(DateIssue) as exc:
                resolve(day, clock, zone, "")
            self.assertEqual(exc.exception.code, code)

    def test_past_manual(self):
        with self.assertRaisesRegex(ValueError, "прошла"):
            server._calendar_bytes(server.CalendarTask(deadline_at="2025-12-31T23:59:59Z"))
