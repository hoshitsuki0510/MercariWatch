"""Exercise anonymous Windows receivers against a live local aiohttp server."""
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import secrets
import tomllib
import unittest
from unittest.mock import patch

from aiohttp import WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from monitor import Monitor
from rules import Listing
from server import app_for
from store import connect


class PublicStream(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = tomllib.loads(Path(__file__).with_name("watch.toml").read_text(encoding="utf-8"))
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.watch = Monitor(self.db, config, None)
        self.watch.rate = Decimal("0.04")
        self.item = Listing("m10000000001", "maimai DX PASS ソルト", "", 1400,
                            image="https://static.mercdn.net/thumb/test.jpg")
        owner = secrets.token_urlsafe(32)
        self.headers = {"Authorization": "Bearer " + owner}
        self.client = TestClient(TestServer(app_for(self.watch, {"owner": owner})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_new_and_reduced_with_no_replay_or_private_fields(self):
        self.watch.save(self.item)
        tracked = replace(self.item, id="m10000000002", yen=1800)
        self.watch.save(tracked)
        async with self.client.ws_connect("/public/live") as friend:
            queue, = self.watch.clients
            self.assertGreater(queue.maxsize, 0)
            queue.put_nowait({"id": "internal", "kind": "digest", "email": "owner@example.org"})
            fresh = replace(self.item, id="m10000000003")
            self.watch.save(fresh)
            self.assertEqual(await friend.receive_json(timeout=2), {
                "id": fresh.id, "kind": "上新", "title": fresh.title, "image": fresh.image,
                "url": fresh.url, "yen": 1400, "total": "56.00"})
            queue.put_nowait({"kind": "降价", "id": tracked.id, "email": "owner@example.org",
                              "digest": ["private"], "title": {"email": "private"}})
            self.assertEqual(await friend.receive_json(timeout=2), {"kind": "降价", "id": tracked.id})
        self.watch.save(replace(tracked, yen=1500))
        async with self.client.ws_connect("/public/live") as friend:
            self.watch.save(replace(tracked, yen=1400))
            price = await friend.receive_json(timeout=2)
            self.assertEqual((price["kind"], price["total"]), ("降价", "56.00"))

    async def test_unidentified_set_skips_both_live_feeds_even_on_reduction(self):
        bundle = replace(self.item, id="m10000000004", title="maimai DX PASS まとめ売り", yen=12000)
        async with self.client.ws_connect("/public/live") as friend, \
                   self.client.ws_connect("/live", headers=self.headers) as owner:
            for yen in (12000, 12000, 11000):
                self.watch.save(replace(bundle, yen=yen))
            self.watch.save(replace(self.item, yen=9000))
            self.watch.save(replace(self.item, yen=8500))
            for ws in (owner, friend):
                for kind in ("上新", "降价"):
                    event = await ws.receive_json(timeout=2)
                    self.assertEqual((event["id"], event["kind"]), (self.item.id, kind))
            self.assertEqual(self.watch.new_events, 2)
            events = self.db.execute("SELECT yen FROM events WHERE id=? ORDER BY seq", (bundle.id,))
            self.assertEqual([r["yen"] for r in events], [12000, 11000])

    async def test_preview_is_private_throttled_and_never_recorded(self):
        async with self.client.ws_connect("/public/live") as first, \
                   self.client.ws_connect("/public/live") as second, \
                   self.client.ws_connect("/live", headers=self.headers) as owner:
            await first.send_str("test")
            await first.send_str("test")
            sample = await first.receive_json(timeout=2)
            self.assertEqual(sample["kind"], "联机测试")
            self.assertTrue(sample["image"])
            self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
            self.watch.save(self.item)
            for ws in (owner, second, first):
                event = await ws.receive_json(timeout=2)
                self.assertEqual((event["id"], event["kind"]), (self.item.id, "上新"))
            await first.send_str("settings")
            self.assertEqual((await first.receive(timeout=2)).type, WSMsgType.CLOSE)

    async def test_heartbeat_omits_all_service_status(self):
        with patch("server.FEED_INTERVAL", 0.05):
            async with self.client.ws_connect("/public/live", headers=self.headers) as ws:
                self.assertEqual(await ws.receive_json(timeout=2), {})

    async def test_only_live_is_public_and_no_browser_origins(self):
        for origin in ("https://example.org", "null", ""):
            with self.assertRaises(WSServerHandshakeError) as failure:
                await self.client.ws_connect("/public/live", headers={"Origin": origin})
            self.assertEqual(failure.exception.status, 403)
        for path in ("/settings", "/live", "/digest-events", "/public/settings",
                     "/public/digest-events", "/public/history", "/public/email"):
            self.assertEqual((await self.client.get(path)).status, 401)
        reply = await self.client.put("/settings", json={"email": "someone@example.org"})
        self.assertEqual(reply.status, 401)
        self.assertEqual(self.db.execute("SELECT count(*) FROM recipients").fetchone()[0], 0)

    async def test_connection_limit_releases_slot_and_preserves_owner(self):
        with patch("server.PUBLIC_LIMIT", 1):
            self.assertEqual((await self.client.get("/public/live")).status, 400)
            async with self.client.ws_connect("/public/live"):
                with self.assertRaises(WSServerHandshakeError) as failure:
                    await self.client.ws_connect("/public/live")
                self.assertEqual(failure.exception.status, 429)
                async with self.client.ws_connect("/live", headers=self.headers) as owner:
                    await owner.send_str("test")
                    self.assertEqual((await owner.receive_json(timeout=2))["kind"], "联机测试")
            async with self.client.ws_connect("/public/live") as friend:
                await friend.send_str("test")
                self.assertEqual((await friend.receive_json(timeout=2))["kind"], "联机测试")
