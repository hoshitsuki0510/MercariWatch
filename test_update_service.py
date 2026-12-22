"""Exercise the release updater against a real SQLite WAL and temporary application."""
import base64
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from deploy.update_service import MODULES, fingerprint, install
from store import connect


class Update(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.app = Path(work.name)
        self.backups = self.app / "snapshots"
        self.db = self.app / "watch.db"
        db = connect(self.db)
        self.addCleanup(db.close)
        with db:
            db.execute("INSERT INTO recipients VALUES('owner','sample@example.invalid',1)")
        self.manifest = {}
        for name in MODULES:
            source = b"release = 1\n"
            if name != "invites.py":
                (self.app/name).write_bytes(source)
            self.manifest[name] = {"previous": None if name == "invites.py" else fingerprint(source),
                                   "content": base64.b64encode(b"release = 2\n")}
        self.args = self.manifest, self.app, self.db, self.backups

    def test_preserve_wal_and_idempotent(self):
        reload = Mock()
        self.assertEqual(install(*self.args, reload), "installed")
        self.assertEqual(install(*self.args, reload), "already-current")
        reload.assert_called_once_with()
        backup, = self.backups.iterdir()
        with closing(sqlite3.connect(backup/"watch.db")) as snapshot:
            self.assertEqual(snapshot.execute("SELECT user FROM recipients").fetchone(), ("owner",))
        for name in MODULES:
            self.assertEqual((self.app/name).read_bytes(), b"release = 2\n")

    def test_unexpected_edit_stops_before_changes(self):
        (self.app/"monitor.py").write_bytes(b"unknown = 3")
        reload = Mock()
        with self.assertRaises(ValueError):
            install(*self.args, reload)
        reload.assert_not_called()
        self.assertFalse((self.app/"invites.py").exists())
        self.assertFalse(self.backups.exists())

    def test_failed_restart_restores_all_previous_modules(self):
        reload = Mock(side_effect=[RuntimeError("health check"), None])
        with self.assertRaises(RuntimeError):
            install(*self.args, reload)
        self.assertEqual(reload.call_count, 2)
        self.assertFalse((self.app/"invites.py").exists())
        self.assertEqual((self.app/"server.py").read_bytes(), b"release = 1\n")
        self.assertTrue(self.db.exists())
