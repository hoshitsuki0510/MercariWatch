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
from rules import Listing, classify, quote
from server import app_for
from store import CHINA, connect, day_window, lookup, put, record, report_ids

CONFIG = tomllib.loads(Path("watch.toml").read_text(encoding="utf-8"))
RATE = Decimal("0.04")
CARD = Listing("m10000000000", "maimai DX GOLD PASS ソルト", "", 1500)


class Rules(unittest.TestCase):
    def test_confirmed_targets_regardless_of_price_or_quantity(self):
        mixed = replace(CARD, title="maimai でらっくすパス まとめ売り",
                        description="ソルトあり\nアシッド×1\nリズ 1枚\nラズ 1枚\nソルト缶バッジ 2枚", yen=60000)
        q = quote(mixed, RATE, CONFIG)
        self.assertEqual((q["roles"], q["yen"], q["total"]), (["Acid", "Lis", "Salt"], 60000, "2400.00"))
        for key in ("unit", "count", "ok"):
            self.assertNotIn(key, q)
        self.assertEqual(quote(CARD, Decimal("0.040001"), CONFIG)["total"], "60.00")
        for title, desc, expected in [
            ("maimai ＤＸ ＦＲＥＥＤＯＭ ＰＡＳＳ", "キャラクター：リズ", ["Lis"]),
            ("でらパス Salt・Acid・Lis 3枚セット", "", ["Acid", "Lis", "Salt"]),
            ("maimai DX PASS ソルト", "10枚セット まとめ売り", ["Salt"]),
            ("maimai DX PASS 幼少アシッドあり 10枚セット", "", ["Acid"]),
            ("maimai DX PASS SET", "ソルトも入っています。バラ売り不可", ["Salt"]),
            ("maimai DX PASS ソルト", "キャラクター：ソルト", ["Salt"]),
            ("maimai DX PASS ソルト 傷なし", "汚れはありません", ["Salt"]),
            ("maimai DX PASS セット", "ソルト 売り切れ\nリズ", ["Lis"]),
        ]:
            with self.subTest(title=title):
                self.assertEqual(classify(replace(CARD, title=title, description=desc), CONFIG), expected)
        # Existing deployments can retain their old role table without a budget filter.
        old = {"maimai": {"dx_pass": {"roles": {"Salt": 1}}}}
        self.assertEqual(quote(mixed, RATE, old)["roles"], ["Salt"])

    def test_digest_only_or_ignored(self):
        for title, desc in [
            ("maimai DX PASS まとめ売り", ""),
            ("でらパス 7sRef セット", "写真をご覧ください"),
            ("maimai DX PASS", "10枚セット\n検索用：ソルト アシッド"),
            ("maimai DX PASS set", "画像の通りです"),
        ]:
            self.assertEqual(classify(replace(CARD, title=title, description=desc), CONFIG), [], title)
        for name in ("7sRef", "ラズ", "プリズム", "ソルト キーホルダー", "ランダム ソルト",
                     "ソルトを除く", "ソルトなし", "ソルト 売り切れ", "アクリルセット", "1枚", "ラズ・しゃま 2枚セット"):
            self.assertIsNone(classify(replace(CARD, title="maimai DX PASS "+name), CONFIG), name)
        for item in (replace(CARD, available=False), replace(CARD, yen=0),
                     replace(CARD, title="maimai ソルト セット"),
                     replace(CARD, title="maimai DX PASS セット", description="ソルトは含まれていません"),
                     replace(CARD, title="maimai DX PASS セット", description="ランダムで1枚\nリズ\nソルト"),
                     replace(CARD, title="maimai DX PASS ソルト", description="ソルト 売切れ")):
            self.assertIsNone(quote(item, RATE, CONFIG))

    def test_history(self):
        td = self.enterContext(tempfile.TemporaryDirectory())
        path = str(Path(td) / "watch.db")
        db = connect(path)
        self.addCleanup(db.close)

        def price(n, rate=RATE):
            return record(db, replace(CARD, yen=n), 101, rate, CONFIG)

        self.assertEqual(price(2000)["kind"], "上新")
        self.assertIsNone(price(2000, Decimal("0.02")))
        self.assertEqual(price(1800)["kind"], "降价")
        self.assertEqual(price(1600)["kind"], "降价")
        db.close()
        db = connect(path)
        self.addCleanup(db.close)
        self.assertIsNone(price(1600))
        self.assertIsNone(price(1700))
        self.assertEqual(price(1650)["kind"], "降价")
        self.assertEqual(lookup(db, CARD.id)["first_yen"], 2000)

    def test_set_confirmed_later_notifies_once(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        bundle = replace(CARD, title="maimai DX PASS セット")
        self.assertIsNone(record(db, bundle, 100, RATE, CONFIG))
        self.assertIsNone(record(db, replace(bundle, yen=1400), 101, RATE, CONFIG))
        named = replace(bundle, description="ソルト入り", yen=1400)
        self.assertEqual(record(db, named, 102, RATE, CONFIG)["kind"], "上新")
        self.assertIsNone(record(db, named, 103, RATE, CONFIG))
        self.assertEqual(record(db, replace(named, yen=1300), 104, RATE, CONFIG)["kind"], "降价")

    def test_seed_and_new(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        self.assertIsNone(record(db, CARD, 100, RATE, CONFIG, baseline=True))
        self.assertEqual(record(db, replace(CARD, yen=1200), 101, RATE, CONFIG)["kind"], "降价")
        new = replace(CARD, id="m10000000001")
        self.assertEqual(record(db, new, 102, RATE, CONFIG)["kind"], "上新")
        self.assertEqual(record(db, replace(new, yen=1400), 103, RATE, CONFIG)["kind"], "降价")
        self.assertIsNone(record(db, replace(new, yen=1200, available=False), 104, RATE, CONFIG))
        self.assertEqual(lookup(db, new.id)["track"], 0)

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

    async def test_upgrade_restores_checks_without_new_alerts(self):
        db = connect(":memory:")
        self.addCleanup(db.close)
        now = int(time.time())
        recent = replace(CARD, yen=6000)
        for key, age in ((recent.id, 86400), ("m20000000002", 15*86400)):
            record(db, replace(recent, id=key), now-age, RATE, CONFIG)
        with db:
            db.execute("UPDATE products SET track=0")  # Legacy state after 上新
            db.execute("DELETE FROM events")
        market = Mock(detail=AsyncMock(return_value=replace(recent, yen=5900)))
        watch = Monitor(db, CONFIG, market)
        watch.rate = RATE
        self.assertEqual(lookup(db, "m20000000002")["track"], 0)
        self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        await watch.recheck()
        market.detail.assert_awaited_once_with(recent.id)
        self.assertEqual([tuple(r) for r in db.execute("SELECT kind, yen FROM events")], [("降价", 5900)])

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
        self.assertEqual(lookup(self.db,CARD.id)["track"],1)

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
        self.assertEqual(lookup(self.db, CARD.id)["track"], 1)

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
        self.assertIn("共 2 件",send.call_args.args[2])
        self.assertIn("¥64.00", send.call_args.args[2])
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
