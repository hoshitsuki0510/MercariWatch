"""Legacy subscription compatibility with a temporary SQLite database."""
import concurrent.futures
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

import invites
from server import app_for
from store import connect


def token():
    return secrets.token_urlsafe(32)


def auth(key):
    return {"Authorization": "Bearer " + key}


def seed_legacy(db, name, invite):
    with db:
        db.execute("""INSERT INTO subscriptions(name,user,invitation,expires)
                      VALUES(?,?,?,?)""",
                   (name, "friend:" + name, invites.digest(invite), int(time.time()) + 3600))


class Subscriptions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "watch.db"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.watch = SimpleNamespace(db=self.db, clients=set(), status=lambda: {})
        self.owner = token()
        self.client = TestClient(TestServer(app_for(self.watch, {"owner": self.owner})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.invite = token()
        seed_legacy(self.db, "first", self.invite)

    async def claim(self, status=200, **payload):
        response = await self.client.post("/activate", json=payload)
        self.assertEqual(response.status, status)
        if status == 200:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            key = (await response.json())["key"]
            self.assertRegex(key, r"^[A-Za-z0-9_-]{43}$")
            return key

    async def email(self, key, value=None, status=200):
        if value is None:
            response = await self.client.get("/settings", headers=auth(key))
        else:
            response = await self.client.put("/settings", json={"email": value}, headers=auth(key))
        self.assertEqual(response.status, status)
        if status == 200:
            return (await response.json())["email"]

    async def test_independent_accounts_and_revocation(self):
        await self.email(self.owner, "owner@example.org")
        first = await self.claim(invite=self.invite)
        await self.claim(401, invite=self.invite)
        await self.claim(401, invite=self.invite, device=token())
        invite = token()
        seed_legacy(self.db, "second", invite)
        second = await self.claim(invite=invite, device=token())
        self.assertEqual(await self.email(first), "")
        self.assertEqual(await self.email(first, "first@example.org"), "first@example.org")
        self.assertEqual(await self.email(second), "")
        await self.email(second, "second@example.org")
        async with self.client.ws_connect("/live", headers=auth(first)) as ws:
            queue = next(iter(self.watch.clients))
            event = {"kind": "上新", "id": "m10000000001"}
            queue.put_nowait(event)
            self.assertEqual(await ws.receive_json(timeout=2), event)
            invites.administer(self.path, {"action": "revoke", "name": "first"})
            queue.put_nowait(event)
            self.assertEqual((await ws.receive(timeout=2)).type, WSMsgType.CLOSE)
        await self.email(first, status=401)
        await self.claim(401, invite=self.invite)
        self.assertEqual(await self.email(second), "second@example.org")
        self.assertEqual(await self.email(self.owner), "owner@example.org")
        rows = self.db.execute("SELECT email FROM recipients")
        self.assertEqual({row[0] for row in rows}, {"second@example.org", "owner@example.org"})

    async def test_device_retry_and_expiry(self):
        payload = {"invite": self.invite, "device": token()}
        key = await self.claim(**payload)
        reopened = connect(self.path)
        self.addCleanup(reopened.close)
        self.watch.db = reopened
        self.assertEqual(await self.claim(**payload), key)
        await self.claim(401, invite=self.invite, device=token())
        await self.claim(401, invite=self.invite)
        await self.email(self.invite, status=401)
        self.assertTrue(all(secret not in "\n".join(reopened.iterdump())
                            for secret in (self.invite, payload["device"], key)))
        pending = token()
        seed_legacy(reopened, "pending", pending)
        with reopened:
            reopened.execute("UPDATE subscriptions SET expires=0")
        await self.claim(401, **payload)
        await self.claim(401, invite=pending)
        self.assertEqual(await self.email(key), "")

    async def test_no_open_access_or_cross_origin_activation(self):
        for path in ("/settings", "/live", "/activate"):
            self.assertEqual((await self.client.get(path)).status, 401)
        await self.claim(400)
        await self.claim(400, invite=42)
        await self.claim(400, invite=self.invite, device="invalid")
        await self.claim(401, invite=token())
        response = await self.client.post("/activate", json={"invite": self.invite},
                                          headers={"Origin": "https://example.org"})
        self.assertEqual(response.status, 403)
        await self.claim(invite=self.invite)

    async def test_one_winner_from_separate_connections(self):
        barrier = threading.Barrier(2, timeout=3)

        def attempt(device):
            db = sqlite3.connect(self.path)
            try:
                barrier.wait()
                return invites.activate(db, self.invite, device)
            finally:
                db.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, [token(), token()]))
        self.assertEqual(sum(bool(value) for value in results), 1)

    async def test_legacy_administration_cannot_issue_new_invitations(self):
        with self.assertRaises(ValueError):
            invites.administer(self.path, {"action": "issue", "name": "new", "digest": "00" * 32})
        self.assertIsNone(self.db.execute("SELECT 1 FROM subscriptions WHERE name='new'").fetchone())
        await self.claim(invite=self.invite)
