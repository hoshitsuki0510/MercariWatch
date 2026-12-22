import asyncio
import hashlib
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import time
import tomllib
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from monitor import Monitor
from rules import Listing, match_cards, quote
from server import app_for
from store import CHINA, connect, day_window, lookup, put, record, report_ids

CONFIG = tomllib.loads(Path("watch.toml").read_text(encoding="utf-8"))
RATE = Decimal("0.04")
CARD = Listing("m10000000000", "maimai DX GOLD PASS ソルト", "", 1500)


class Rules(unittest.TestCase):
    def test_mixed(self):
        mixed = replace(CARD, title="maimai でらっくすパス 5枚セット",
                        description="ソルト2枚\nアシッド×1\nリズ 1枚\nラズ 1枚\nソルト缶バッジ 2枚", yen=6000)
        q = quote(mixed, RATE, CONFIG)
        self.assertEqual((q["count"], q["unit"], q["total"], q["ok"]), (4, "60.00", "240.00", True))
        self.assertFalse(quote(replace(mixed, yen=6001), RATE, CONFIG)["ok"])
        self.assertTrue(quote(CARD, RATE, CONFIG)["ok"])
        self.assertFalse(quote(CARD, Decimal("0.040001"), CONFIG)["ok"])

    def test_alias_and_description(self):
        self.assertEqual(match_cards("maimai ＤＸ ＦＲＥＥＤＯＭ ＰＡＳＳ", "キャラクター：リズ"), {"Lis":1})
        self.assertEqual(match_cards("でらパス Salt・Acid・Lis 3枚セット", ""), {"Salt":1,"Lis":1,"Acid":1})
        self.assertEqual(match_cards(CARD.title, "キャラクター：ソルト"), {"Salt":1})
        for name in ("7sRef", "ラズ", "プリズム", "ソルト キーホルダー", "リズ まとめ売り", "幼少アシッドあり 10枚セット"):
            self.assertFalse(match_cards("maimai DX PASS "+name, ""), name)

    def test_no_guess_from_bundle_total(self):
        self.assertFalse(match_cards("maimai DX PASS ソルト", "10枚セット まとめ売り"))
        self.assertEqual(match_cards("maimai DX PASS ソルト・リズ 2枚セット", ""), {"Salt":1,"Lis":1})

    def test_history(self):
        with tempfile.TemporaryDirectory() as td:
            path = str(Path(td) / "watch.db")
            db = connect(path)
            def price(n, rate=RATE):
                return record(db, replace(CARD, yen=n), 101, rate, CONFIG)
            self.assertIsNone(price(2000))
            self.assertIsNone(price(2000, Decimal("0.02")))
            self.assertIsNone(price(1600))
            self.assertEqual(price(1500)["kind"], "降价")
            db.close()
            db = connect(path)
            self.assertIsNone(price(1500))
            self.assertIsNone(price(1550))
            self.assertIsNone(price(1700))
            self.assertEqual(price(1490)["kind"], "降价")
            self.assertEqual(lookup(db,CARD.id)["first_yen"],2000)
            db.close()

    def test_seed_and_new(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        self.assertIsNone(record(db, CARD, 100, RATE, CONFIG, baseline=True))
        self.assertIsNone(record(db, replace(CARD, yen=1200), 101, RATE, CONFIG))
        new = replace(CARD, id="m10000000001")
        self.assertEqual(record(db, new, 102, RATE, CONFIG)["kind"],"上新")
        for n in [1400,2000,1200]:
            self.assertIsNone(record(db, replace(new, yen=n), 103, RATE, CONFIG))

    def test_day(self):
        end = int(datetime(2026,12,21,9,tzinfo=CHINA).timestamp())
        self.assertEqual(day_window(end),(end-86400,end))
        self.assertEqual(day_window(end-1),(end-172800,end-86400))
        db = connect(":memory:")
        self.addCleanup(db.close)
        for i,t in enumerate([end-86401,end-86400,end-1,end]):
            record(db,replace(CARD,id=str(i)),t,RATE,CONFIG)
        self.assertEqual(report_ids(db,end),["2","1"])


class Pipeline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.monitor = Monitor(self.db, CONFIG, Mock())
        self.monitor.rate = RATE
        self.monitor.refresh_after = time.time()+1000

    async def test_late_seed_and_search_failure(self):
        self.monitor.market.search = AsyncMock(side_effect=OSError())
        with self.assertRaises(RuntimeError):
            await self.monitor.scan()
        self.monitor.market.search = AsyncMock(return_value=[replace(CARD, title="maimai DX PASS")])
        self.monitor.market.detail = AsyncMock(return_value=CARD)
        await self.monitor.scan()
        with self.db:
            self.db.execute("UPDATE products SET checked=0")
        await self.monitor.recheck()
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertEqual(lookup(self.db,CARD.id)["track"],0)

    async def test_await_detail_before_alerting(self):
        self.monitor.market.search = AsyncMock(return_value=[])
        await self.monitor.scan()
        sold = replace(CARD, id="m10000000002")
        self.monitor.market.search.return_value = [CARD, sold]
        self.monitor.market.detail = AsyncMock(side_effect=TimeoutError())
        await self.monitor.scan()
        self.assertEqual(self.monitor.new_events, 0)
        await self.monitor.scan()
        self.assertEqual(self.monitor.market.detail.await_count, 2)
        with self.db:
            self.db.execute("UPDATE products SET checked=0")
        details = {CARD.id: CARD, sold.id: replace(sold, available=False)}
        self.monitor.market.detail.side_effect = details.__getitem__
        await self.monitor.recheck()
        await self.monitor.scan()
        self.assertEqual([tuple(row) for row in self.db.execute("SELECT id,kind FROM events")],
                         [(CARD.id, "上新")])
        self.assertFalse(lookup(self.db, sold.id)["available"])

    async def test_seed_detail_timeout_stays_silent(self):
        self.monitor.market.search = AsyncMock(return_value=[CARD])
        self.monitor.market.detail = AsyncMock(side_effect=[TimeoutError(), CARD])
        await self.monitor.scan()
        with self.db:
            self.db.execute("UPDATE products SET checked=0")
        await self.monitor.recheck()
        self.assertEqual(self.monitor.market.detail.await_count, 2)
        self.assertEqual(self.monitor.new_events, 0)
        self.assertEqual(lookup(self.db, CARD.id)["track"], 0)

    async def test_partial_search_and_recovery(self):
        count = len(CONFIG["monitor"]["search"])
        self.monitor.market.search = AsyncMock(side_effect=[OSError()] + [[] for _ in range(count-1)])
        await self.monitor.scan()
        headers = {"Authorization": "Bearer " + "a"*32}
        async with TestClient(TestServer(app_for(self.monitor, {"alice": "a"*32}))) as client:
            async with client.get("/settings", headers=headers) as reply:
                status = await reply.json()
            self.assertEqual((status["searchesOk"], status["searchesTotal"]), (count-1, count))
            self.monitor.market.search = AsyncMock(return_value=[])
            await self.monitor.scan()
            async with client.get("/settings", headers=headers) as reply:
                restored = await reply.json()
            self.assertEqual(restored["searchesOk"], count)
            self.assertFalse(restored["retrying"])

    @patch.dict("os.environ", SMTP_HOST="smtp.example.invalid", SMTP_FROM="owner@example.invalid",
                SMTP_PASSWORD="dummy", REPORT_RECIPIENT_SHA256=hashlib.sha256(b"test@example.org").hexdigest())
    async def test_mail(self):
        end = day_window(time.time())[1]
        with self.db:
            put(self.db,"started",end-100000)
            self.db.execute("INSERT INTO recipients VALUES ('owner','test@example.org',?)",(end-1000,))
        products = {str(i):replace(CARD,id=str(i)) for i in range(4)}
        for item in products.values():
            record(self.db,item,end-1,RATE,CONFIG)
        products["1"] = replace(CARD, id="1", available=False)
        products["2"] = replace(CARD, id="2", yen=1600)
        del products["3"]
        self.monitor.market.detail = AsyncMock(side_effect=lambda key:products[key])
        send = Mock(side_effect=[OSError(),None])
        for delay in (0, 60, 120):
            await self.monitor.reports(end+delay,send)
        self.assertEqual(send.call_count,2)
        self.assertIn("共 1 件",send.call_args.args[2])
        self.assertIn("/item/0",send.call_args.args[2])
        self.assertIn("有 1 件商品暂时无法核实状态", send.call_args.args[2])
        self.assertIn("云端监控未覆盖整个时段", send.call_args.args[2])

    async def test_sample_is_private_and_does_not_enter_report(self):
        users = {"alice": "a"*32, "bob": "b"*32}
        async with TestClient(TestServer(app_for(self.monitor, users))) as client:
            async with client.ws_connect("/live", headers={"Authorization": "Bearer " + users["alice"]}) as alice, \
                       client.ws_connect("/live", headers={"Authorization": "Bearer " + users["bob"]}) as bob:
                await alice.send_str("test")
                sample = await alice.receive_json(timeout=2)
                self.assertEqual(sample["kind"], "联机测试")
                self.assertIsNone(lookup(self.db, sample["id"]))
                self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
                self.monitor.save(CARD)
                self.assertEqual((await bob.receive_json(timeout=2))["kind"], "上新")
                self.assertEqual((await alice.receive_json(timeout=2))["kind"], "上新")

    async def test_online_only(self):
        users = {"alice":"a"*32,"bob":"b"*32}
        headers = {"Authorization":"Bearer "+users["alice"]}
        async with TestClient(TestServer(app_for(self.monitor,users))) as client:
            self.assertEqual((await client.get("/settings")).status,401)
            r = await client.put("/settings",json={"email":"alice@example.org"},headers=headers)
            self.assertEqual((await r.json())["email"],"alice@example.org")
            r = await client.get("/settings",headers={"Authorization":"Bearer "+users["bob"]})
            self.assertEqual((await r.json())["email"],"")
            self.monitor.save(CARD)
            async with client.ws_connect("/live",headers=headers) as ws:
                self.monitor.save(replace(CARD,id="m10000000001"))
                self.assertEqual((await ws.receive_json(timeout=2))["id"],"m10000000001")
            self.monitor.save(replace(CARD,id="m10000000002"))
            async with client.ws_connect("/live",headers=headers) as ws:
                self.monitor.save(replace(CARD,id="m10000000003"))
                self.assertEqual((await ws.receive_json(timeout=2))["id"],"m10000000003")
