"""Persistent IMAP cursor and reply state for the Hermes mail workflow."""
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from email.utils import make_msgid
import imaplib
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import unicodedata
from datetime import timezone

from . import event_dates

DB = Path(__file__).resolve().parents[1] / "data" / "mail_state.db"
ID = re.compile(r"<[^<>\s]+@[^<>\s]+>")


def account():
    return json.dumps([os.getenv("MAIL_IMAP_HOST", "imap.gmail.com"),
                       os.environ["MAIL_USERNAME"].strip().lower(),
                       os.getenv("MAIL_FOLDER", "INBOX").strip() or "INBOX"])


@contextmanager
def transaction():
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not DB.exists():
        DB.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS cursors (account TEXT PRIMARY KEY, validity INTEGER, last_uid INTEGER)")
            db.execute("""CREATE TABLE IF NOT EXISTS mail (
                id INTEGER PRIMARY KEY, account TEXT, validity INTEGER, uid INTEGER,
                mid TEXT, sender TEXT, subject TEXT, body TEXT, date TEXT,
                root INTEGER, status TEXT, reply_id TEXT, reply_text TEXT,
                UNIQUE(account, validity, uid), UNIQUE(account, mid))""")
            db.execute("CREATE INDEX IF NOT EXISTS mail_queue ON mail(account,status,uid)")
            db.execute("CREATE INDEX IF NOT EXISTS mail_thread ON mail(account,root)")
            db.execute("CREATE INDEX IF NOT EXISTS mail_replies ON mail(account,reply_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS calendar_entries (
                account TEXT NOT NULL, sender TEXT NOT NULL, title TEXT NOT NULL,
                kind TEXT NOT NULL, instant TEXT NOT NULL, mail_id INTEGER NOT NULL REFERENCES mail(id),
                reserved_at INTEGER NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY(account,sender,title,kind,instant))""")
            yield db
    finally:
        db.close()


@contextmanager
def inbox():
    host, user, folder = json.loads(account())
    with imaplib.IMAP4_SSL(host, int(os.getenv("MAIL_IMAP_PORT", "993")),
                          ssl_context=ssl.create_default_context(), timeout=30) as client:
        client.login(os.environ["MAIL_USERNAME"].strip(), os.environ["MAIL_PASSWORD"].strip())
        if client.select(folder, readonly=True)[0] != "OK":
            raise RuntimeError("Не удалось открыть почтовую папку")
        yield client


def _number(client, name):
    value = client.response(name)[1][0]
    if not value or not value.isdigit():
        raise RuntimeError(f"IMAP не вернул {name}")
    return int(value)


def scan():
    """Snapshot UIDNEXT first. Later scans never advance past an unprocessed batch."""
    key = account()
    with inbox() as client:
        validity = _number(client, "UIDVALIDITY")
        high = _number(client, "UIDNEXT") - 1
        with transaction() as db:
            old = db.execute("SELECT * FROM cursors WHERE account=?", (key,)).fetchone()
            if not old or old["validity"] != validity:
                # UID rollover invalidates all old pointers. Never reply to old mail.
                db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?)", (key, validity, high))
                db.execute("UPDATE mail SET status='ignored' WHERE account=? AND status='pending'", (key,))
                return False
            last = old["last_uid"]
        if high > last:
            ok, data = client.uid("search", None, "UID", f"{last+1}:{high}")
            if ok != "OK":
                raise RuntimeError("Ошибка поиска IMAP")
            uids = sorted(int(x) for x in data[0].split() if last < int(x) <= high)
            batch = uids[:25]
            with transaction() as db:
                db.executemany("""INSERT OR IGNORE INTO mail(account,validity,uid,status)
                                  VALUES (?,?,?,'pending')""", [(key, validity, uid) for uid in batch])
                db.execute("""UPDATE cursors SET last_uid=max(last_uid,?)
                              WHERE account=? AND validity=?""",
                           (batch[-1] if len(uids) > len(batch) else high, key, validity))
    with transaction() as db:
        return bool(db.execute("SELECT 1 FROM mail WHERE account=? AND status='pending'", (key,)).fetchone())


def _sender(msg):
    header = msg["From"]
    if not header or len(msg.get_all("From")) != 1 or header.defects or len(header.addresses) != 1:
        return None
    address = header.addresses[0].addr_spec
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[A-Za-z0-9.-]+", address):
        return None
    addr = address.lower()
    if (addr == os.environ["MAIL_USERNAME"].strip().lower()
            or re.match(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon|postmaster)([+@._-])", addr)
            or msg.get("Auto-Submitted", "no").strip().lower() != "no"
            or msg.get("Precedence", "").lower() in {"bulk", "list", "junk", "auto_reply"}
            or msg.get("Return-Path", "").strip() == "<>"
            or msg.get_content_type() == "multipart/report"
            or any(h in msg for h in ("List-Id", "List-Unsubscribe", "X-Autoreply", "X-Autorespond", "X-Auto-Response-Suppress"))
            or msg.get("X-Spam-Flag", "").lower() == "yes"
            or msg.get("X-Spam-Status", "").lower().startswith("yes")):
        return None
    return address


def _store(db, row, msg, body):
    sender = _sender(msg)
    mid = str(msg.get("Message-ID", "")).strip()
    if not ID.fullmatch(mid) or not mid.isascii() or len(mid) > 250:
        mid = None
    key = row["account"]
    if not sender or not body or (mid and db.execute(
            "SELECT 1 FROM mail WHERE account=? AND mid=?", (key, mid)).fetchone()):
        db.execute("UPDATE mail SET status='ignored' WHERE id=?", (row["id"],))
        return
    root = row["id"]
    refs = ID.findall(f"{msg.get('References', '')} {msg.get('In-Reply-To', '')}")
    for ref in reversed(refs[-30:]):
        parent = db.execute("""SELECT * FROM mail WHERE account=? AND (reply_id=? OR mid=?)
                               AND sender=? COLLATE NOCASE""", (key, ref, ref, sender)).fetchone()
        if parent:
            root = parent["root"]
            break
    subject = " ".join(str(msg.get("Subject", "")).split())[:200]
    db.execute("""UPDATE mail SET mid=?,sender=?,subject=?,date=?,body=?,root=? WHERE id=?""",
               (mid, sender, subject, str(msg.get("Date", "")), body, root, row["id"]))


def pending(body_reader):
    """Expose one message at a time, always in UID order."""
    key = account()
    for _ in range(5):
        with transaction() as db:
            row = db.execute("SELECT * FROM mail WHERE account=? AND status='pending' ORDER BY uid LIMIT 1",
                             (key,)).fetchone()
        if not row:
            return []
        if row["sender"]:
            return [thread(str(row["uid"]))]
        with inbox() as client:
            if _number(client, "UIDVALIDITY") != row["validity"]:
                raise RuntimeError("Сменился UIDVALIDITY, дождитесь проверки почты")
            ok, parts = client.uid("fetch", str(row["uid"]), "(BODY.PEEK[]<0.262145>)")
            if ok != "OK":
                raise RuntimeError("Ошибка чтения IMAP")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
        # Large MIME attachments often follow a complete text part. Only read
        # the prefix, never pass a partial text part to Hermes as complete.
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        body = None
        if raw and (len(raw) <= 262144 or msg.is_multipart()):
            if len(raw) > 262144:
                msg.set_payload(msg.get_payload()[:-1])
            body = body_reader(msg)
            if body.startswith("[В письме нет доступной текстовой части."):
                body = None
        with transaction() as db:
            if db.execute("SELECT 1 FROM mail WHERE id=? AND sender IS NULL AND status='pending'",
                          (row["id"],)).fetchone():
                _store(db, row, msg, body)
                if db.execute("SELECT 1 FROM mail WHERE id=? AND status='pending'",
                              (row["id"],)).fetchone():
                    break
    else:
        return []
    return [thread(str(row["uid"]))]


def _current(db, uid):
    row = db.execute("""SELECT m.* FROM mail m JOIN cursors c USING(account,validity)
                        WHERE account=? AND uid=? AND status='pending' AND sender IS NOT NULL""",
                     (account(), uid)).fetchone()
    if not row:
        raise ValueError("Нет такого ожидающего письма")
    return row


def _history(db, row):
    return db.execute("SELECT * FROM mail WHERE account=? AND root=? AND id<=? ORDER BY id",
                      (account(), row["root"], row["id"])).fetchall()


def thread(uid):
    with transaction() as db:
        row = _current(db, uid)
        history = _history(db, row)
        return {"default_timezone": event_dates.default_zone(), "uid": str(row["uid"]), "source_message_id": f"email_{row['root']}",
                "clarifications": sum(x["status"] == "waiting_reply" for x in history),
                "closed": any(x["status"] in ("completed", "duplicate", "failed", "sending") for x in history),
                "messages": [{k: x[k] for k in ("subject", "body", "date", "reply_text")}
                             for x in history[-5:]]}


def _reserve_events(db, row, title, entries):
    """Reserve each new ICS component before committing the SMTP claim."""
    normalized = " ".join(unicodedata.normalize("NFKC", title).casefold().split())
    included, duplicates = set(), []
    keys = []
    for kind, when in entries.items():
        instant = when.astimezone(timezone.utc).replace(microsecond=0).isoformat()
        key = (row["account"], row["sender"].casefold(), normalized, kind, instant)
        previous = db.execute("""SELECT m.status, unixepoch()-e.reserved_at AS age FROM calendar_entries e
            JOIN mail m ON e.mail_id=m.id
            WHERE e.account=? AND e.sender=? AND e.title=? AND e.kind=? AND e.instant=?""",
                              key).fetchone()
        if previous is None:
            keys.append((*key, row["id"]))
            included.add(kind)
        elif previous["status"] == "completed":
            label = "Дедлайн" if kind == "deadline" else "Событие"
            verb = "создан" if kind == "deadline" else "создано"
            duplicates.append(f"{label} «{title}» на {when.isoformat()} уже {verb} ранее.")
        else:
            # Unknown SMTP outcome: never promise delivery or send another ICS.
            if previous["status"] == "sending" and previous["age"] < 300:
                return "sending", set(), []
            return "failed", set(), []
    db.executemany("""INSERT INTO calendar_entries
        (account,sender,title,kind,instant,mail_id) VALUES (?,?,?,?,?,?)""", keys)
    return "ready", included, duplicates


def finish(uid, status, body="", send=None, *, calendar=None, summary=None):
    duplicates = []
    attachment = None
    with transaction() as db:
        row = _current(db, uid)
        history = _history(db, row)
        if status == "ignored" or any(x["status"] in ("completed", "duplicate", "failed", "sending") for x in history):
            status = "ignored"
        elif status == "waiting_reply" and sum(x["status"] == "waiting_reply" for x in history) >= 3:
            status = "failed"
        if status in ("ignored", "failed"):
            db.execute("UPDATE mail SET status=? WHERE id=?", (status, row["id"]))
            return {"sent": False, "status": status}
        if calendar is not None:
            title, entries, render = calendar
            outcome, included, duplicates = _reserve_events(db, row, title, entries)
            if outcome == "sending":
                return {"sent": False, "status": "busy"}
            if outcome == "failed":
                db.execute("UPDATE mail SET status='failed' WHERE id=?", (row["id"],))
                return {"sent": False, "status": "failed", "code": "unknown_delivery"}
            if included:
                attachment = render(included)
                if summary:
                    body += "\n" + summary(included)
            else:
                status = "duplicate"
                body = "Здравствуйте!"
            if duplicates:
                body += "\n\n" + "\n".join(duplicates)
        reply_id = make_msgid(domain=os.environ["MAIL_USERNAME"].strip().split("@")[-1])
        # Commit before SMTP. A crash after acceptance must never cause a second send.
        db.execute("UPDATE mail SET status='sending',reply_id=?,reply_text=? WHERE id=?",
                   (reply_id, body, row["id"]))
    headers = {"Auto-Submitted": "auto-replied", "Message-ID": reply_id,
               "X-Auto-Response-Suppress": "All"}
    if row["mid"]:
        headers["In-Reply-To"] = row["mid"]
        headers["References"] = " ".join(v for x in history[-5:] for v in (x["mid"], x["reply_id"]) if v)
    subject = re.sub(r"^(re:\s*)+", "", row["subject"], flags=re.I) or "Событие"
    try:
        send(row["sender"], "Re: " + subject, body, attachment, headers=headers)
    except BaseException:
        status = "failed"
        raise
    finally:
        with transaction() as db:
            db.execute("UPDATE mail SET status=? WHERE id=?", (status, row["id"]))
    return {"sent": True, "status": status, "duplicates": len(duplicates)}

