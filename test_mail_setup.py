"""Check the migration from an acknowledged local report without making network calls."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import smtplib
import tempfile
import time
import unittest
from unittest.mock import Mock

from deploy.install_mail import configure
from deploy.mail_setup import receipt
from store import connect, day_window


class MailSetup(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.enterContext(closing(connect(":memory:")))
        self.env = self.folder / "service.env"
        self.backups = self.folder / "backups"
        self.original = b"WATCH_USERS='{}'\nOTHER=keep\n"
        self.env.write_bytes(self.original)
        self.email = "reader@example.invalid"
        self.end = day_window(int(time.time()))[1]
        pin = hashlib.sha256(self.email.encode()).hexdigest()
        self.values = ["sender@gmail.com", "test"*4, pin, self.end, int(time.time())]
        with self.db:
            self.db.execute("INSERT INTO recipients VALUES ('owner',?,?)", (self.email, self.end-1))
        self.auth = Mock()
        self.restart = Mock()

    def configure(self):
        return configure(self.env, self.backups, self.db, self.values, self.auth, self.restart)

    def test_reject_wrapped_powershell_payload_before_login(self):
        self.values = {"value": self.values, "Count": 5}
        self.assertEqual(self.configure(), "FORMAT-ERROR")
        self.auth.assert_not_called()
        self.assertEqual(self.env.read_bytes(), self.original)

    def test_persist_only_confirmed_receipt_and_preserve_configuration(self):
        self.assertEqual(self.configure(), "OK")
        self.assertEqual(self.configure(), "OK")
        self.assertTrue(self.env.read_bytes().startswith(self.original))
        self.assertEqual(self.env.read_bytes().count(b"SMTP_FROM="), 1)
        reports = self.db.execute("SELECT email,cutoff,sent FROM reports").fetchall()
        self.assertEqual([tuple(r) for r in reports], [(self.email,self.end,self.values[-1])])

    def test_invalid_password_and_changed_recipient_leave_service_running(self):
        self.auth.side_effect = TimeoutError()
        self.assertEqual(self.configure(), "NETWORK-ERROR")
        self.auth.side_effect = smtplib.SMTPAuthenticationError(535,b"refused")
        self.assertEqual(self.configure(), "AUTH-REFUSED")
        self.auth.side_effect = None
        self.db.execute("UPDATE recipients SET email='other@example.invalid'")
        self.assertEqual(self.configure(), "BINDING-FAILED")
        self.assertEqual(self.env.read_bytes(), self.original)
        self.assertIsNone(self.db.execute("SELECT 1 FROM reports").fetchone())
        self.restart.assert_not_called()

    def test_sender_domain_selects_tls_host_and_preserves_receipt(self):
        for domain in ("qq.com", "163.com", "gmail.com"):
            self.values[0] = "sender@" + domain
            self.assertEqual(self.configure(), "OK")
            env = self.env.read_text()
            self.assertIn("SMTP_HOST=smtp." + domain + "\n", env)
            self.assertIn("SMTP_PORT=465\n", env)
            self.assertIn("SMTP_FROM=sender@" + domain + "\n", env)
            self.assertEqual(self.db.execute("SELECT count(*) FROM reports").fetchone()[0], 1)

    def test_reject_untrusted_providers_before_auth(self):
        for email in ("a@qq.com.invalid", "a@gmail.com\nSMTP_BCC=bad", "a@163.com:465"):
            self.values[0] = email
            self.assertEqual(self.configure(), "ERROR")
        self.auth.assert_not_called()
        self.assertEqual(self.env.read_bytes(), self.original)

    def test_revert_credentials_if_service_fails(self):
        self.restart.side_effect = [RuntimeError(), None]
        self.assertEqual(self.configure(), "ROLLBACK")
        self.assertEqual(self.env.read_bytes(), self.original)
        self.assertEqual(self.restart.call_count, 2)

    def test_unconfirmed_local_delivery_blocks_setup(self):
        from datetime import datetime
        from deploy.mail_setup import CHINA
        with closing(sqlite3.connect(self.folder/"digest.db")) as local, local:
            local.executescript("""
            CREATE TABLE recipient(id INTEGER PRIMARY KEY,digest TEXT);
            CREATE TABLE deliveries(day TEXT PRIMARY KEY,sent INTEGER);
            """)
            local.execute("INSERT INTO recipient VALUES(1,?)", (self.values[2],))
            day = datetime.fromtimestamp(self.end, CHINA).date().isoformat()
            local.execute("INSERT INTO deliveries VALUES (?,NULL)", (day,))
        with self.assertRaises(ValueError):
            receipt(self.folder)
