import json
import os
from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from icalendar import Calendar

import mail_state as state
import qternel_server as server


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
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(state, "DB", Path(tmp) / "mail.db"))
        self.enterContext(patch.dict(os.environ, MAIL_USERNAME="bot@example.org",
                                     MAIL_PASSWORD="test", MAIL_SMTP_PORT="465"))
        self.box = Inbox()
        self.enterContext(patch("mail_state.inbox")).return_value.__enter__.return_value = self.box
        self.send = self.enterContext(patch("qternel_server.smtplib.SMTP_SSL")).return_value.send_message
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
