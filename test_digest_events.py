"""The daily snapshot includes offline deals and never leaks the owner's recipient."""
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch, AsyncMock
import tomllib

from aiohttp.test_utils import TestClient, TestServer

from monitor import Monitor
from server import app_for
from store import connect, put, day_window


class DailySnapshot(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        config = tomllib.loads(Path("watch.toml").read_text(encoding="utf-8"))
        self.watch = Monitor(self.db, config, SimpleNamespace(search=AsyncMock(return_value=[])))
        self.watch.rates = AsyncMock()
        self.auth = {"Authorization": "Bearer " + "a"*43}
        self.other = {"Authorization": "Bearer " + "b"*43}
        self.client = TestClient(TestServer(app_for(self.watch, {"owner": "a"*43, "friend": "b"*43})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.start, self.end = day_window(int(time.time()))
        self.url = "/digest-events?cutoff=" + str(self.end)
        self.db.execute("INSERT INTO recipients VALUES('owner','local@example.invalid',?)", (self.end-1,))
        self.db.commit()

    async def test_owner_only_current_window(self):
        self.assertEqual((await self.client.get(self.url)).status, 401)
        self.assertEqual((await self.client.get(self.url, headers=self.other)).status, 403)
        for headers, allowed in ((self.auth, True), (self.other, False)):
            data = await (await self.client.get("/settings", headers=headers)).json()
            self.assertIs(data["digestEvents"], allowed)
        for url in ("/digest-events", self.url+"0", self.url+"&cutoff=3"):
            self.assertEqual((await self.client.get(url, headers=self.auth)).status, 400)
        with patch("server.mail_ready", return_value=True):
            self.assertEqual((await self.client.get(self.url, headers=self.auth)).status, 409)
        self.db.execute("DELETE FROM recipients")
        self.assertEqual((await self.client.get(self.url, headers=self.auth)).status, 409)

    @patch("server.mail_ready", return_value=False)
    async def test_offline_window_and_coverage(self, _):
        for number, when in [(1,self.start-1),(2,self.start),(3,self.start+1),
                             (2,self.end-1),(4,self.end)]:
            self.db.execute("INSERT INTO events(id,at,kind) VALUES(?,?,'降价')",
                            (f"m10000000{number}",when))
        async def snapshot():
            response = await self.client.get(self.url, headers=self.auth)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return await response.json()

        expected = {"ids":["m100000002","m100000003"],"cutoff":self.end,"partial":True}
        self.assertEqual(await snapshot(), expected)
        with self.db:
            put(self.db, "last_full_scan", self.end-30)
            put(self.db, "full_coverage_since", self.start-30)
        with patch("monitor.time.time", return_value=self.end):
            await self.watch.scan()
        self.assertEqual(await snapshot(), dict(expected, partial=False))
        with patch("monitor.time.time", return_value=self.end+240):
            await self.watch.scan()
        self.assertEqual(await snapshot(), expected)
