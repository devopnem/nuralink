"""Unit tests for nuralink_agent.py SQLite snapshots, vCard parsing, and backup rotation."""

from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from nuralink.remote import nuralink_agent as agent  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestAgentSqliteFixtures(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _create_contacts_db(self) -> Path:
        db = self.base / "contacts.db"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE folder_id (uid TEXT PRIMARY KEY, vcard TEXT)")
        vc1 = (
            "BEGIN:VCARD\r\n"
            "VERSION:3.0\r\n"
            "UID:eds-001\r\n"
            "FN:Ahmed Benali\r\n"
            "TEL;TYPE=CELL:+213 550 12 34 56\r\n"
            "TEL;TYPE=WORK:+213-21-00-11-22\r\n"
            "EMAIL;TYPE=HOME:ahmed@example.org\r\n"
            "NOTE:Line one\\nLine two\\, with comma\r\n"
            "END:VCARD"
        )
        vc2 = (
            "BEGIN:VCARD\r\n"
            "VERSION:3.0\r\n"
            "UID:eds-002\r\n"
            "FN:أحمد بن علي\r\n"
            "TEL;TYPE=CELL:0550123456\r\n"
            "END:VCARD"
        )
        vc3 = (
            "BEGIN:VCARD\r\n"
            "VERSION:3.0\r\n"
            "UID:eds-003\r\n"
            "FN:Sara\r\n"
            "  Folded\r\n"
            "TEL:+213661998877\r\n"
            "END:VCARD"
        )
        conn.executemany(
            "INSERT INTO folder_id (uid, vcard) VALUES (?, ?)",
            [("eds-001", vc1), ("eds-002", vc2), ("eds-003", vc3)],
        )
        conn.commit()
        conn.close()
        return db

    def _create_calls_db(self) -> Path:
        db = self.base / "records.db"
        conn = sqlite3.connect(str(db))
        conn.execute(
            """
            CREATE TABLE call (
                id INTEGER PRIMARY KEY,
                target TEXT,
                inbound INTEGER,
                start TEXT,
                answered TEXT,
                end TEXT
            )
            """
        )
        conn.executemany(
            "INSERT INTO call (id, target, inbound, start, answered, end) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, "+213550123456", 1, "2026-12-15T10:00:00", "2026-12-15T10:00:05", "2026-12-15T10:02:05"),
                (2, "+213661998877", 0, "2026-12-15T11:30:00", "2026-12-15T11:30:10", "2026-12-15T11:31:10"),
                (3, "+213770000111", 1, "2026-12-15T12:00:00", "", "2026-12-15T12:00:25"),
            ],
        )
        conn.commit()
        conn.close()
        return db

    def _create_chatty_db(self) -> Path:
        db = self.base / "chatty-history.db"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
        conn.execute("CREATE TABLE threads (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("CREATE TABLE thread_members (thread_id INTEGER, user_id INTEGER)")
        conn.execute(
            """
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY,
                thread_id INTEGER,
                who INTEGER,
                direction INTEGER,
                time INTEGER,
                message TEXT
            )
            """
        )
        conn.execute("INSERT INTO users (id, username) VALUES (1, '+213550123456')")
        conn.execute("INSERT INTO users (id, username) VALUES (2, '+213661998877')")
        conn.execute("INSERT INTO threads (id, name) VALUES (10, '+213550123456')")
        conn.execute("INSERT INTO threads (id, name) VALUES (20, '')")
        conn.execute("INSERT INTO thread_members (thread_id, user_id) VALUES (20, 2)")
        conn.executemany(
            "INSERT INTO messages (id, thread_id, who, direction, time, message) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (100, 10, 1, -1, 1765792800, "السلام عليكم"),
                (101, 10, 1, 1, 1765792860, "وعليكم السلام! It's working."),
                (102, 20, 2, -1, 1765793000, "Second thread resolved via thread_members"),
            ],
        )
        conn.commit()
        conn.close()
        return db

    def test_contacts_sqlite_readonly_and_duplicates(self) -> None:
        db = self._create_contacts_db()
        before_hash = _sha256(db)

        contacts = agent.read_contacts_from_sqlite(db)
        self.assertEqual(len(contacts), 3)
        self.assertEqual(_sha256(db), before_hash, "Original contacts.db must not be modified")

        by_uid = {c["uid"]: c for c in contacts}
        self.assertEqual(by_uid["eds-001"]["full_name"], "Ahmed Benali")
        self.assertEqual(len(by_uid["eds-001"]["phones"]), 2)
        self.assertEqual(by_uid["eds-001"]["note"], "Line one\nLine two, with comma")
        self.assertEqual(by_uid["eds-002"]["full_name"], "أحمد بن علي")
        self.assertIn("Folded", by_uid["eds-003"]["full_name"])

        dups = agent.find_duplicate_contacts(contacts)
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["key"], "550123456")

    def test_vcard_roundtrip_and_split(self) -> None:
        contact = {
            "uid": "u-42",
            "full_name": "Nura User",
            "phones": [{"number": "+213550000001", "label": "CELL"}],
            "emails": [{"address": "nura@example.com", "label": "WORK"}],
            "note": "Hello, world\nSecond line",
        }
        v = agent.build_vcard(contact)
        blocks = agent.split_vcards(v + "\r\n" + v)
        self.assertEqual(len(blocks), 2)
        parsed = agent.parse_vcard(blocks[0])
        self.assertEqual(parsed["full_name"], "Nura User")
        self.assertEqual(parsed["phones"][0]["number"], "+213550000001")
        self.assertEqual(parsed["emails"][0]["address"], "nura@example.com")
        self.assertEqual(parsed["note"], "Hello, world\nSecond line")

    def test_contacts_backup_rotation(self) -> None:
        db = self._create_contacts_db()
        backup_dir = self.base / "backups"
        for _ in range(13):
            agent.backup_contacts_db(db_path=db, backup_dir=backup_dir, keep=10)
            time.sleep(0.002)
        backups = list(backup_dir.glob("contacts-*.db"))
        self.assertEqual(len(backups), 10)

    def test_calls_sqlite_snapshot(self) -> None:
        db = self._create_calls_db()
        before_hash = _sha256(db)

        calls = agent.read_calls_from_sqlite(db)
        self.assertEqual(_sha256(db), before_hash, "Original records.db must not be modified")
        self.assertEqual(len(calls), 3)

        by_id = {c["id"]: c for c in calls}
        self.assertEqual(by_id[1]["direction"], "incoming")
        self.assertEqual(by_id[1]["duration"], 120)
        self.assertEqual(by_id[2]["direction"], "outgoing")
        self.assertEqual(by_id[2]["duration"], 60)
        self.assertEqual(by_id[3]["direction"], "missed")

    def test_chatty_sms_sqlite_snapshot(self) -> None:
        db = self._create_chatty_db()
        before_hash = _sha256(db)

        threads_res = agent.read_sms_from_sqlite(db)
        self.assertEqual(_sha256(db), before_hash, "Original chatty-history.db must not be modified")
        threads = threads_res["threads"]
        self.assertEqual(len(threads), 2)
        peers = {t["thread_id"]: t["peer"] for t in threads}
        self.assertEqual(peers["10"], "+213550123456")
        self.assertEqual(peers["20"], "+213661998877")

        msgs_res = agent.read_sms_from_sqlite(db, thread_id="10")
        msgs = msgs_res["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["direction"], "incoming")
        self.assertEqual(msgs[0]["body"], "السلام عليكم")
        self.assertEqual(msgs[1]["direction"], "outgoing")
        self.assertEqual(msgs[1]["body"], "وعليكم السلام! It's working.")


    def test_parse_apk_upgrade_line(self) -> None:
        item = agent.parse_apk_upgrade_line("wayland-libs-cursor-1.26.0-r0          < 1.26.0-r1")
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item["name"], "wayland-libs-cursor")
        self.assertEqual(item["installed"], "1.26.0-r0")
        self.assertEqual(item["available"], "1.26.0-r1")
        self.assertIsNone(agent.parse_apk_upgrade_line("Installed:                                Available:"))

    def test_calls_gom_schema_skips_internal_table(self) -> None:
        db = self.base / "gom_records.db"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE _gom_version (version INTEGER)")
        conn.executemany("INSERT INTO _gom_version (version) VALUES (?)", [(1,), (2,)])
        conn.execute(
            "CREATE TABLE calls (id INTEGER PRIMARY KEY, target TEXT, inbound INTEGER, start TEXT, answered TEXT, end TEXT)"
        )
        conn.execute(
            "INSERT INTO calls (id, target, inbound, start, answered, end) VALUES (1, '+213550998877', 1, '2026-12-16T07:00:00', '2026-12-16T07:00:04', '2026-12-16T07:01:04')"
        )
        conn.commit()
        conn.close()

        calls = agent.read_calls_from_sqlite(db)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["target"], "+213550998877")
        self.assertEqual(calls[0]["duration"], 60)

    def test_sms_delete_message_and_thread_with_backup(self) -> None:
        db = self._create_chatty_db()
        bdir = self.base / "chatty_backups"

        res1 = agent.delete_sms_message_sqlite(db, "100", backup_dir=bdir)
        self.assertEqual(res1["deleted"], 1)
        self.assertTrue(Path(res1["backup"]).exists())
        msgs = agent.read_sms_from_sqlite(db, thread_id="10")["messages"]
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["id"], "101")

        res2 = agent.delete_sms_thread_sqlite(db, "10", backup_dir=bdir)
        self.assertEqual(res2["deleted_messages"], 1)
        threads = agent.read_sms_from_sqlite(db)["threads"]
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0]["thread_id"], "20")

    def test_merge_contact_dicts(self) -> None:
        c1 = {
            "uid": "u1",
            "full_name": "Ahmed",
            "phones": [{"number": "0550123456", "label": "CELL"}],
            "emails": [{"address": "a@example.org", "label": "HOME"}],
            "note": "First note",
        }
        c2 = {
            "uid": "u2",
            "full_name": "Ahmed Benali",
            "phones": [
                {"number": "+213 550 12 34 56", "label": "CELL"},
                {"number": "+213661000111", "label": "WORK"},
            ],
            "emails": [
                {"address": "A@example.org", "label": "HOME"},
                {"address": "work@example.org", "label": "WORK"},
            ],
            "note": "Second note",
        }
        merged = agent.merge_contact_dicts([c1, c2])
        self.assertEqual(merged["uid"], "u2")
        self.assertEqual(merged["full_name"], "Ahmed Benali")
        self.assertEqual(len(merged["phones"]), 2)
        self.assertEqual(len(merged["emails"]), 2)
        self.assertIn("First note", merged["note"])
        self.assertIn("Second note", merged["note"])

if __name__ == "__main__":
    unittest.main()
