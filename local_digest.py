"""Prepare one owner-only report for a trusted mail connector. Never sends mail."""
import argparse
import asyncio
from contextlib import closing
from datetime import datetime
import hashlib
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import tomllib
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from rules import quote
from source import Market, exchange
from store import CHINA, connect, day_window, report_body

ROOT = Path(__file__).resolve().parent


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _get_json(path):
    lines = (ROOT.parent / "PRIVATE" / "connection.txt").read_text("utf-8-sig").splitlines()
    origin = urlsplit(lines[1].strip())
    key = lines[4].strip()
    if (origin.scheme != "https" or not origin.hostname or origin.username is not None
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,}", key)):
        raise ValueError("Invalid profile")
    req = Request(f"https://{origin.netloc}{path}")
    req.add_unredirected_header("Authorization", f"Bearer {key}")
    with build_opener(NoRedirect()).open(req, timeout=12) as response:
        if response.status != 200:
            raise ValueError("Unexpected response")
        body = response.read(65537)
        if len(body) > 65536:
            raise ValueError("Response too large")
        return json.loads(body)


def settings():
    prefs = _get_json("/settings")
    email = prefs["email"].strip()
    if email and (len(email) > 254 or not re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", email, re.ASCII)):
        raise ValueError("Invalid recipient")
    return email, prefs["mail"] is not False, prefs.get("digestEvents") is True


def cloud_window(end):
    try:
        data = _get_json(f"/digest-events?cutoff={end}")
    except (OSError, HTTPException, ValueError, RecursionError):
        # No request details in logs. Older or unavailable servers use the journal.
        return None
    if not isinstance(data, dict) or type(data.get("cutoff")) is not int or data["cutoff"] != end:
        return None
    ids = data.get("ids")
    if (not isinstance(data.get("partial"), bool) or not isinstance(ids, list)
            or any(not isinstance(key, str) or not re.fullmatch(r"m[0-9]{8,14}", key) for key in ids)):
        return None
    return list(dict.fromkeys(ids)), data["partial"]


def china_date(timestamp):
    return datetime.fromtimestamp(timestamp, CHINA).date().isoformat()


def window(folder, start, end):
    ticks, latest = [start, end], {}
    for stamp in (start, end):
        try:
            lines = (folder / f"{china_date(stamp)}.log").read_text("utf-8-sig").splitlines()
        except FileNotFoundError:
            continue
        for line in lines:
            match = re.fullmatch(r"([0-9]{10}) (-|m[0-9]{8,14})", line)
            if not match or not start <= (ts := int(match[1])) < end:
                continue
            if match[2] == "-":
                ticks.append(ts)
            else:
                latest[match[2]] = max(ts, latest.get(match[2], 0))
    ticks.sort()
    if len(ticks) == 2 and not latest:
        return None
    partial = any(b - a > 120 for a, b in zip(ticks, ticks[1:]))
    return sorted(latest, key=latest.get, reverse=True), partial


async def recheck(ids):
    if not ids:
        return []
    config = tomllib.loads((ROOT / "watch.toml").read_text("utf-8"))
    with closing(connect(":memory:")) as db:
        rate = await exchange(db)
    market = Market()
    items = []
    try:
        for key in ids:
            # Market.detail handles retries. An unknown result defers this edition.
            item = await market.detail(key)
            result = quote(item, rate, config)
            if result and result["ok"]:
                result["title"] = " ".join(result["title"].split())[:200]
                items.append(result)
    finally:
        await market.close()
    return items


def run(folder, args, now):
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "digest.db")) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS recipient(id INTEGER PRIMARY KEY, digest TEXT, since INTEGER);
            CREATE TABLE IF NOT EXISTS deliveries(day TEXT PRIMARY KEY, receipt TEXT UNIQUE, sent INTEGER);
        """)
        if args.action in ("mark-sent", "release"):
            with db:
                if args.action == "mark-sent":
                    changed = db.execute("UPDATE deliveries SET sent=coalesce(sent, ?) WHERE receipt=?",
                                         (now, args.receipt))
                    status = "sent"
                else:
                    changed = db.execute("DELETE FROM deliveries WHERE receipt=? AND sent IS NULL",
                                         (args.receipt,))
                    status = "released"
            return {"status": status if changed.rowcount else "no_match"}

        email, smtp, supports_events = settings()
        if smtp or not email:
            return {"status": "smtp_enabled" if smtp else "disabled"}
        digest = hashlib.sha256(email.encode()).hexdigest()
        if args.action == "pin":
            with db:
                db.execute("""INSERT INTO recipient VALUES(1, ?, ?)
                              ON CONFLICT(id) DO UPDATE SET digest=excluded.digest, since=excluded.since
                              WHERE recipient.digest <> excluded.digest""", (digest, now))
            (folder / "digest.enabled").write_text(digest, encoding="ascii")
            return {"status": "pinned"}

        start, end = day_window(now)
        pin = db.execute("SELECT digest,since FROM recipient WHERE id=1").fetchone()
        if not pin or pin[0] != digest:
            return {"status": "recipient_unconfirmed"}
        if pin[1] >= end:
            return {"status": "not_due"}
        day = china_date(end)
        subject = f"煤炉好价日报 · {day}"
        delivery = db.execute("SELECT receipt,sent FROM deliveries WHERE day=?", (day,)).fetchone()
        if delivery:
            if delivery[1] is not None:
                return {"status": "already_sent"}
            return {"status": "pending", "receipt": delivery[0], "subject": subject}
        records = cloud_window(end) if supports_events else None
        if records is not None:
            ids, partial = records
        else:
            local = window(folder / "events", start, end)
            if local is None:
                return {"status": "no_coverage"}
            ids, gaps = local
            partial = True
        items = asyncio.run(recheck(ids))
        report = {"day": day, "partial": partial, "count": len(items)}
        if not args.connector:
            return {"status": "preview", **report}
        # Recheck delivery settings immediately before releasing the addressed message.
        if settings()[:2] != (email, False):
            return {"status": "settings_changed"}
        lines = report_body(day, items).splitlines()
        if records is None:
            lines[1] = f"本机收到的提醒中，复查时仍在售且符合预算的商品共 {len(items)} 件。"
            note = "本机仅记录了部分时段，离线期间可能有遗漏。" if gaps else "本机记录可能有遗漏。"
            lines.insert(1, f"云端记录不可用，本期仅汇总本机提醒。{note}")
        elif partial:
            lines[1] = f"云端记录的提醒中，复查时仍在售且符合预算的商品共 {len(items)} 件。"
            lines.insert(1, "云端仅记录了部分时段，可能有遗漏。")
        receipt = secrets.token_hex(16)
        with db:
            changed = db.execute("INSERT OR IGNORE INTO deliveries VALUES(?,?,NULL)", (day, receipt))
        if not changed.rowcount:
            return {"status": "claimed"}
        return {"status": "ready", **report, "receipt": receipt,
                "to": email, "subject": subject, "body": "\n".join(lines)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("pin")
    actions.add_parser("prepare").add_argument("--connector", action="store_true")
    for action in ("mark-sent", "release"):
        actions.add_parser(action).add_argument("receipt")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        result = run(Path(os.environ["LOCALAPPDATA"]) / "MercariWatch", args, int(time.time()))
    except Exception:
        # HTTP failures can contain private URLs or addresses. Keep them off stdout/stderr.
        print(json.dumps({"status": "unavailable"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
