from argparse import Namespace
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

from local_digest import china_date, run, window, settings, cloud_window, NoRedirect
from rules import Listing
from store import CHINA, day_window

END = int(datetime(2026, 12, 22, 9, tzinfo=CHINA).timestamp())
START, _ = day_window(END)
CARD = Listing("m10000000000", "maimai DX GOLD PASS ソルト", "", 1500)
EMAIL = "owner@example.invalid"


class Digest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.logs = self.folder / "events"
        self.logs.mkdir()
        self.settings = self.enterContext(patch("local_digest.settings", return_value=(EMAIL, False, False)))

    def command(self, action="prepare", *, now=END, connector=True, receipt=None):
        return run(self.folder, Namespace(action=action, connector=connector, receipt=receipt), now)

    def log(self, ts, value="-"):
        with (self.logs / f"{china_date(ts)}.log").open("a", encoding="utf-8") as out:
            out.write(f"{ts} {value}\n")

    def test_window(self):
        self.log(START - 1, "m11111111")
        self.log(START, CARD.id)
        self.log(START + 1, "m22222222")
        self.log(END - 2, CARD.id)
        self.log(END - 1, "wrong")
        self.log(END, "m33333333")
        self.assertEqual(window(self.logs, START, END), ([CARD.id, "m22222222"], True))
        for ts in range(START, END, 60):
            self.log(ts)
        self.assertEqual(window(self.logs, START, END), ([CARD.id, "m22222222"], False))

    def test_recipient_and_smtp(self):
        self.assertEqual(self.command(), {"status": "recipient_unconfirmed"})
        self.assertFalse((self.folder / "digest.enabled").exists())
        self.command("pin", now=END - 60)
        import hashlib
        self.assertEqual((self.folder / "digest.enabled").read_text("ascii"), hashlib.sha256(EMAIL.encode()).hexdigest())
        self.command("pin")  # Repeating a pin does not postpone the first edition.
        self.assertEqual(self.command(), {"status": "no_coverage"})
        self.log(END - 30)
        self.settings.return_value = (EMAIL, True, False)
        self.assertEqual(self.command(), {"status": "smtp_enabled"})
        self.settings.return_value = ("", False, False)
        self.assertEqual(self.command(), {"status": "disabled"})
        self.settings.return_value = ("new@example.invalid", False, False)
        self.assertEqual(self.command(), {"status": "recipient_unconfirmed"})
        self.command("pin")
        self.assertEqual(self.command(), {"status": "not_due"})

    def test_changed_during_recheck(self):
        self.command("pin", now=START)
        self.log(END - 60)
        self.settings.side_effect = [(EMAIL, False, False), (EMAIL, True, False)]
        self.assertEqual(self.command(), {"status": "settings_changed"})
        self.settings.side_effect = None
        self.assertEqual(self.command()["status"], "ready")

    def test_receipt(self):
        self.command("pin", now=START)
        self.log(END - 30)
        preview = self.command(connector=False)
        self.assertEqual(preview, dict(status="preview", count=0, day="2026-12-22", partial=True))
        report = self.command()
        self.assertEqual(report["to"], EMAIL)
        self.assertIn("部分时段", report["body"])
        pending = self.command()
        self.assertEqual(pending["status"], "pending")
        self.assertNotIn("to", pending)
        self.assertEqual(pending["receipt"], report["receipt"])
        self.assertEqual(self.command("release", receipt=report["receipt"])["status"], "released")
        second = self.command()
        self.assertNotEqual(report["receipt"], second["receipt"])
        for _ in range(2):
            self.assertEqual(self.command("mark-sent", receipt=second["receipt"])["status"], "sent")
        self.assertEqual(self.command("release", receipt=second["receipt"])["status"], "no_match")
        self.assertEqual(self.command(), {"status": "already_sent"})

    @patch("local_digest.exchange", return_value=Decimal("0.04"))
    @patch("local_digest.Market")
    def test_recheck(self, market, exchange):
        self.command("pin", now=START)
        for index in range(3):
            self.log(START + index, f"m1000000000{index}")
        market.return_value.close = AsyncMock()
        detail = market.return_value.detail = AsyncMock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            self.command()
        market.return_value.close.assert_awaited_once()
        detail.side_effect = [replace(CARD, available=False), replace(CARD, id="m10000000001", yen=1501), CARD]
        report = self.command()
        self.assertEqual(report["count"], 2)
        self.assertIn("¥60.04", report["body"])
        self.assertIn(CARD.url, report["body"])
        self.assertIn("¥60.00", report["body"])

    @patch("local_digest._get_json")
    @patch("local_digest.exchange", return_value=Decimal("0.04"))
    @patch("local_digest.Market")
    def test_cloud_when_desktop_offline(self, market, exchange, fetch):
        self.settings.return_value = (EMAIL, False, True)
        self.command("pin", now=START)
        fetch.return_value = {"cutoff": END, "partial": False, "ids": [CARD.id, CARD.id, "m11111111"]}
        market.return_value.close = AsyncMock()
        detail = market.return_value.detail = AsyncMock(side_effect=[CARD, replace(CARD, available=False)])
        report = self.command()
        self.assertEqual((report["status"], report["count"], report["partial"]), ("ready", 1, False))
        self.assertIn(CARD.url, report["body"])
        self.assertNotIn("本机", report["body"])
        self.assertEqual(detail.await_count, 2)
        self.assertEqual(self.command()["status"], "pending")
        self.command("mark-sent", receipt=report["receipt"])
        self.assertEqual(self.command()["status"], "already_sent")
        fetch.assert_called_once_with(f"/digest-events?cutoff={END}")

    @patch("local_digest._get_json")
    def test_partial_cloud_takes_precedence(self, fetch):
        self.settings.return_value = (EMAIL, False, True)
        self.command("pin", now=START)
        self.log(START, CARD.id)
        fetch.return_value = {"cutoff": END, "partial": True, "ids": []}
        with patch("local_digest.Market") as market:
            report = self.command()
            market.assert_not_called()
        self.assertTrue(report["partial"])
        self.assertIn("云端仅记录了部分时段", report["body"])

    @patch("local_digest._get_json")
    @patch("local_digest.recheck", return_value=[])
    def test_invalid_cloud_and_old_server_use_local_journal(self, check, fetch):
        self.command("pin", now=START)
        self.settings.return_value = (EMAIL, False, True)
        fetch.side_effect = TimeoutError("redacted")
        self.assertEqual(self.command(), {"status": "no_coverage"})
        self.log(START, CARD.id)
        report = self.command()
        self.assertIn("仅汇总本机提醒", report["body"])
        self.assertNotIn("redacted", report["body"])
        self.command("release", receipt=report["receipt"])
        fetch.side_effect = None
        valid = dict(cutoff=END, ids=["m12345678"], partial=False)
        for data in [None, [], {}, dict(valid, cutoff=START), dict(valid, cutoff=float(END)),
                     dict(valid, partial=0), dict(valid, ids="m12345678"),
                     dict(valid, ids=[None]), dict(valid, ids=["m12345678", "bad"])]:
            with self.subTest(data=data):
                fetch.return_value = data
                self.assertTrue(self.command(connector=False)["partial"])
                check.assert_awaited_with([CARD.id])
        self.settings.return_value = (EMAIL, False, False)
        fetch.reset_mock()
        for ts in range(START, END, 60):
            self.log(ts)
        report = self.command()
        self.assertTrue(report["partial"])
        self.assertIn("仅汇总本机提醒", report["body"])
        fetch.assert_not_called()

    @patch("local_digest.build_opener")
    def test_https_settings(self, opener):
        # Use the real settings function imported before setUp's client stub.
        repo = self.folder / "repo"
        private = self.folder / "PRIVATE"
        private.mkdir()
        with patch("local_digest.ROOT", repo):
            for scheme in ("http", "https"):
                (private / "connection.txt").write_text(
                    f"x\n{scheme}://example.invalid/profile\nx\nx\n" + "a" * 43, encoding="utf-8-sig")
                if scheme == "http":
                    with self.assertRaises(ValueError):
                        settings()
                    opener.assert_not_called()
                    continue
                response = opener.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = b'{"email":"owner@example.invalid", "mail":false}'
                self.assertEqual(settings(), (EMAIL, False, False))
                req = opener.return_value.open.call_args.args[0]
                self.assertEqual(req.full_url, "https://example.invalid/settings")
                self.assertEqual(req.get_method(), "GET")
                self.assertNotIn("Authorization", req.headers)
                self.assertIsInstance(opener.call_args.args[0], NoRedirect)
                self.assertIsNone(opener.call_args.args[0].redirect_request(req, None, 302, "", {}, ""))
                response.read.return_value = b'{"email":"owner@example.invalid","mail":false,"digestEvents":true}'
                self.assertEqual(settings(), (EMAIL, False, True))
                response.read.return_value = b" " * 65537
                self.assertIsNone(cloud_window(END))
                response.read.assert_called_with(65537)
                req = opener.return_value.open.call_args.args[0]
                self.assertEqual(req.full_url, f"https://example.invalid/digest-events?cutoff={END}")
                self.assertEqual(req.get_method(), "GET")
                self.assertEqual(req.unredirected_hdrs.get("Authorization"), "Bearer " + "a" * 43)
                self.assertIsInstance(opener.call_args.args[0], NoRedirect)
                response.read.return_value = b"{"
                self.assertIsNone(cloud_window(END))
                response.status = 401
                self.assertIsNone(cloud_window(END))
