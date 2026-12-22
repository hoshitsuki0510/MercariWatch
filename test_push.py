"""Offline integration test for the same live feed used by the Windows client."""
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import time
import tomllib
import unittest
from unittest.mock import AsyncMock, Mock

from aiohttp.test_utils import TestClient, TestServer

from monitor import Monitor
from rules import Listing
from server import app_for
from store import connect


class LiveFeed(unittest.IsolatedAsyncioTestCase):
    async def test_scan_and_recheck_deliver_once_to_online_clients(self):
        config = tomllib.loads(Path(__file__).with_name("watch.toml").read_text(encoding="utf-8"))
        db = connect(":memory:")
        self.addCleanup(db.close)
        market = Mock()
        watch = Monitor(db, config, market)
        watch.rates = AsyncMock(return_value=Decimal("0.04"))
        watch.rate = watch.rates.return_value

        seed = Listing("m10000000001", "maimai DX PASS ソルト", "", 1400)
        tracked = replace(seed, id="m10000000002", yen=1800)
        fresh = replace(seed, id="m10000000003", title="maimai DX PASS 3枚セット",
                        description="アシッド×1\nリズ 1枚\nラズ 1枚", yen=3000,
                        created=int(time.time()), image="https://static.mercdn.net/thumb/test.jpg")
        details = {item.id: item for item in (seed, tracked, fresh)}
        market.detail = AsyncMock(side_effect=details.__getitem__)
        market.search = AsyncMock(return_value=[seed, tracked])
        headers = {"Authorization": "Bearer " + "a" * 32}
        async with TestClient(TestServer(app_for(watch, {"local": "a" * 32}))) as client:
            async with client.ws_connect("/live", headers=headers) as ws:
                await watch.scan()  # Seed all search terms with existing listings.
                market.search.return_value = [replace(fresh, description="")]
                await watch.scan()
                alert = await ws.receive_json(timeout=2)
                self.assertEqual((alert["kind"], alert["id"], alert["image"], alert["url"]),
                                 ("上新", fresh.id, fresh.image, fresh.url))
                self.assertEqual((alert["count"], alert["unit"], alert["total"]), (2, "60.00", "120.00"))
                await watch.scan()  # Repeated search results should not enqueue another alert.

                # The tracked listing is no longer on the first search page.
                for yen, expected in [(1500, "60.00"), (1400, "56.00")]:
                    details[tracked.id] = replace(tracked, yen=yen)
                    with db:
                        db.execute("UPDATE products SET checked=0 WHERE id=?", (tracked.id,))
                    await watch.recheck()
                    alert = await ws.receive_json(timeout=2)
                    self.assertEqual((alert["kind"], alert["id"], alert["unit"]),
                                     ("降价", tracked.id, expected))

            market.search.return_value = [replace(tracked, yen=1300)]
            details[tracked.id] = market.search.return_value[0]
            await watch.scan()  # Persist an offline event without replaying it.
            async with client.ws_connect("/live", headers=headers) as ws:
                market.search.return_value = [replace(tracked, yen=1200)]
                details[tracked.id] = market.search.return_value[0]
                await watch.scan()
                alert = await ws.receive_json(timeout=2)
                self.assertEqual((alert["kind"], alert["unit"]), ("降价", "48.00"))

        events = db.execute("SELECT id, kind, yen FROM events ORDER BY seq")
        self.assertEqual([tuple(row) for row in events], [(fresh.id, "上新", 3000)] + [
            (tracked.id, "降价", yen) for yen in (1500, 1400, 1300, 1200)
        ])
