"""Friend onboarding with a temporary SQLite database and no external services."""
import concurrent.futures
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

import invites
from server import app_for
from store import connect


def token():
    return secrets.token_urlsafe(32)


def auth(key):
    return {"Authorization": "Bearer " + key}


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
        invites.register(self.db, "first", invites.digest(self.invite))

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
        invites.register(self.db, "second", invites.digest(invite))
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
        invites.register(reopened, "pending", invites.digest(pending))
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

    async def test_package_allowlist_registration_and_rollback(self):
        folder = self.path.parent
        exe = folder / "MercariWatch.exe"
        exe.write_bytes(b"test app")
        (folder / "connection.dat").write_bytes(b"never include")
        args = (exe, folder, "https://example.org/", "sample", "server", None)
        with patch("invites.subprocess.run") as ssh:
            with self.assertRaises(ValueError):
                invites.package(folder / "connection.dat", *args[1:])
            with self.assertRaises(ValueError):
                invites.package(exe, folder, "http://example.org", *args[3:])
            ssh.assert_not_called()
            path = invites.package(*args)
            request = json.loads(ssh.call_args.kwargs["input"])
            with ZipFile(path) as archive:
                self.assertCountEqual(archive.namelist(), ["MercariWatch.exe", "subscription.json"])
                data = json.loads(archive.read("subscription.json"))
            self.assertEqual(data["address"], "https://example.org")
            self.assertNotIn(data["invite"], str(ssh.call_args))
            invites.administer(self.path, request)
            await self.claim(invite=data["invite"], device=token())
            with self.assertRaises(FileExistsError):
                invites.package(*args)
            ssh.assert_called_once()
            path.unlink()
            ssh.side_effect = OSError("offline")
            with self.assertRaises(OSError):
                invites.package(*args)
            self.assertFalse(path.exists())
        admin = []
        archive_path = invites.package(*args[:3], "via-vm", None, None, register=admin.append)
        self.assertEqual(len(admin), 1)
        invites.administer(self.path, admin[0])
        with ZipFile(archive_path) as archive:
            invitation = json.loads(archive.read("subscription.json"))["invite"]
        await self.claim(invite=invitation, device=token())
