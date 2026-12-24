"""Independent cloud delivery tests. No desktop, mail or market connection."""
import asyncio
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import smtplib
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from monitor import Monitor, mail_ready
from server import app_for
from store import connect, day_window, put, record
from test_watch import CARD, CONFIG, RATE


OWNER = "owner@example.invalid"
FRIEND = "friend@example.invalid"
PIN = hashlib.sha256(OWNER.encode()).hexdigest()


class CloudReports(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SMTP_HOST="smtp.example.invalid",
                                     SMTP_FROM="sender@example.invalid", SMTP_USER="sender@example.invalid", SMTP_PASSWORD="stub",
                                     SMTP_PORT="465", REPORT_RECIPIENT_SHA256=PIN))
        self.end = day_window(int(time.time()))[1]
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "watch.db"
        self.restart()
        self.addCleanup(lambda: self.db.close())
        with self.db:
            put(self.db, "started", self.end-100000)
            put(self.db, "full_coverage_since", self.end-90000)
            put(self.db, "last_full_scan", self.end-20)
            self.db.executemany("INSERT INTO recipients VALUES(?,?,?)",
                                [("owner", OWNER, self.end-120), ("friend", FRIEND, self.end-120)])
        self.smtp = self.enterContext(patch("monitor.smtplib.SMTP_SSL")).return_value

    def restart(self):
        if hasattr(self, "db"):
            self.db.close()
        self.db = connect(self.path)
        self.monitor = Monitor(self.db, CONFIG, Mock())
        self.monitor.rates = AsyncMock()
        self.monitor.rate = RATE

    async def test_only_pinned_owner_can_receive(self):
        users = {"owner": "a"*42, "friend": "b"*42}
        async with TestClient(TestServer(app_for(self.monitor, users))) as client:
            auth = {"Authorization": "Bearer " + users["owner"]}
            other = {"Authorization": "Bearer " + users["friend"]}
            url = f"/digest-events?cutoff={self.end}"
            self.assertEqual((await client.get(url, headers=auth)).status, 409)
            self.assertTrue((await (await client.get("/settings", headers=auth)).json())["mail"])
            # An invited user cannot enable mail using the owner's very same address.
            friend = await client.put("/settings", headers=other, json={"email": OWNER})
            self.assertFalse((await friend.json())["mail"])
            with patch.dict(os.environ, REPORT_RECIPIENT_SHA256=""):
                self.assertFalse(mail_ready("owner", OWNER))
                self.assertEqual((await client.get(url, headers=auth)).status, 200)
                await self.monitor.reports(self.end)
            owner = await client.put("/settings", headers=auth, json={"email": FRIEND})
            self.assertFalse((await owner.json())["mail"])
            await self.monitor.reports(self.end+86400)
            self.smtp.send_message.assert_not_called()

    async def test_empty_digest_after_restart_and_concurrent_attempt(self):
        await self.monitor.reports(self.end-1)
        self.smtp.send_message.assert_not_called()
        self.restart()
        await asyncio.gather(self.monitor.reports(self.end+60), self.monitor.reports(self.end+60))
        self.monitor.rates.assert_not_awaited()
        self.restart()
        await self.monitor.reports(self.end+600)
        self.smtp.send_message.assert_called_once()
        message = self.smtp.send_message.call_args.args[0]
        self.assertEqual(message["To"], OWNER)
        self.assertEqual(message["From"].addresses[0].display_name, "好价bot")
        self.assertEqual(message["From"].addresses[0].addr_spec, "sender@example.invalid")
        self.smtp.login.assert_called_once_with("sender@example.invalid", "stub")
        self.assertIn("共 0 件", message.get_content())
        self.assertNotIn("遗漏", message.get_content())
        self.assertNotIn("未计入", message.get_content())
        await self.monitor.reports(self.end+86400)
        self.assertEqual(self.smtp.send_message.call_count, 2)

    async def test_digest_separates_and_rechecks_unnamed_sets(self):
        bundle = replace(CARD, id="m11111111111", title="maimai DX PASS まとめ売り", yen=11000)
        sold = replace(bundle, id="m22222222222")
        target = replace(CARD, yen=12000)
        for item in (bundle, sold, target, replace(bundle, yen=10500)):
            record(self.db, item, self.end-50, RATE, CONFIG)
        self.restart()
        latest = {target.id: target, bundle.id: replace(bundle, yen=10000), sold.id: replace(sold, available=False)}
        self.monitor.market.detail = AsyncMock(side_effect=latest.__getitem__)
        await self.monitor.reports(self.end)
        self.assertEqual(self.monitor.market.detail.await_count, 3)
        body = self.smtp.send_message.call_args.args[0].get_content()
        self.assertIn("共 2 件", body)
        confirmed, uncertain = body.split("角色未明确的套装（仅日报）")
        self.assertIn(target.url, confirmed)
        self.assertIn("¥480.00", confirmed)
        self.assertIn(bundle.url, uncertain)
        self.assertEqual(body.count(bundle.url), 1)
        self.assertIn("10,000 日元", uncertain)
        self.assertIn("¥400.00", uncertain)
        for text in (sold.url, "每张", "预算", "有效单价"):
            self.assertNotIn(text, body)

    async def test_recipient_changed_during_recheck(self):
        with self.db:
            self.db.execute("INSERT INTO events(id,at,kind) VALUES(?,?,'上新')", (CARD.id, self.end-1))

        async def change_owner(key):
            with self.db:
                self.db.execute("UPDATE recipients SET email=? WHERE user='owner'", (FRIEND,))
            return CARD

        self.monitor.market.detail = AsyncMock(side_effect=change_owner)
        await self.monitor.reports(self.end)
        self.monitor.market.detail.assert_awaited_once_with(CARD.id)
        self.smtp.send_message.assert_not_called()

    async def test_retry_definite_failure_then_persist_acknowledgement(self):
        self.smtp.login.side_effect = [TimeoutError(), None, None]
        self.smtp.send_message.side_effect = [smtplib.SMTPDataError(451, b"later"), None]
        self.smtp.close.side_effect = OSError()
        await self.monitor.reports(self.end)
        self.restart()
        await self.monitor.reports(self.end+59)
        self.assertEqual(self.smtp.login.call_count, 1)
        await self.monitor.reports(self.end+60)
        self.restart()
        await self.monitor.reports(self.end+120)
        self.assertEqual(self.smtp.login.call_count, 2)
        await self.monitor.reports(self.end+180)
        self.restart()
        await self.monitor.reports(self.end+3600)
        self.assertEqual(self.smtp.send_message.call_count, 2)
        self.assertIsNotNone(self.db.execute("SELECT sent FROM reports").fetchone()[0])

    async def test_lost_confirmation_holds_only_one_edition(self):
        self.smtp.send_message.side_effect = [smtplib.SMTPServerDisconnected(), None]
        with self.assertLogs(level="ERROR") as logs:
            await self.monitor.reports(self.end)
        self.assertNotIn(OWNER, str(logs.output))
        self.restart()
        self.assertIsNone(self.db.execute("SELECT sent FROM reports").fetchone()[0])
        await self.monitor.reports(self.end+80000)
        self.smtp.send_message.assert_called_once()
        await self.monitor.reports(self.end+86400)
        self.assertEqual(self.smtp.send_message.call_count, 2)
