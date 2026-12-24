import dataclasses
import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from rules import Listing, classify, quote

CHINA = ZoneInfo("Asia/Shanghai")


def day_window(now):
    current = datetime.fromtimestamp(now, CHINA)
    end = current.replace(hour=9, minute=0, second=0, microsecond=0)
    if end > current:
        end -= timedelta(days=1)
    return int((end - timedelta(days=1)).timestamp()), int(end.timestamp())


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS products(
            id TEXT PRIMARY KEY, first_at INTEGER, first_yen INTEGER, last_yen INTEGER,
            checked INTEGER, available INTEGER, first_alert TEXT, track INTEGER, info TEXT);
        CREATE TABLE IF NOT EXISTS events(
            seq INTEGER PRIMARY KEY, id TEXT, at INTEGER, kind TEXT, yen INTEGER, payload TEXT);
        CREATE INDEX IF NOT EXISTS event_time ON events(at);
        CREATE TABLE IF NOT EXISTS recipients(
            user TEXT PRIMARY KEY, email TEXT, since INTEGER);
        CREATE TABLE IF NOT EXISTS subscriptions(
            name TEXT PRIMARY KEY, user TEXT UNIQUE NOT NULL,
            invitation BLOB UNIQUE NOT NULL, expires INTEGER NOT NULL, bearer BLOB UNIQUE);
        CREATE TABLE IF NOT EXISTS reports(
            email TEXT, cutoff INTEGER, sent INTEGER, PRIMARY KEY(email,cutoff));
    """)
    return db


def read(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))


def lookup(db, key):
    return db.execute("SELECT * FROM products WHERE id=?", (key,)).fetchone()


def unpack(row):
    return Listing(**json.loads(row["info"]))


def resume_tracking(db, config, now):
    """Reclassify recent, previously silent listings once. Never replay their alerts."""
    if read(db, "tracking_total_price"):
        return
    cutoff = now - config["monitor"]["recheck_days"] * 86400
    rows = db.execute("""SELECT id, info FROM products
                         WHERE track=0 AND available=1 AND first_at>=?""", (cutoff,))
    ids = [(row["id"],) for row in rows if classify(unpack(row), config) is not None]
    with db:
        db.executemany("UPDATE products SET track=1 WHERE id=?", ids)
        put(db, "tracking_total_price", 1)


def record(db, item, now, rate, config, *, baseline=False, pending=False):
    """Record new listings and reductions, returning only live notifications."""
    result = None if pending else quote(item, rate, config)
    with db:
        old = lookup(db, item.id)
        first = old["first_alert"] if old else None
        initial = baseline or (0 < item.created < int(read(db, "started", now)))
        # 0 ignored, 1 check for reductions, 2/3 missing details for new/seed items.
        track = int(result is not None)
        kind = None
        if pending:
            track = 3 if initial or (old and old["track"] == 3) else 2
        elif result and (not old or old["available"]):
            if not initial and (not old or old["track"] == 2):
                kind = "上新"
            elif old and old["track"] == 1 and old["last_yen"] > item.yen:
                kind = "降价"
            elif result["roles"] and first == "套装上新":
                # The seller has now identified a target in a previously unnamed set.
                kind = "上新"
        if kind:
            if not result["roles"]:
                kind = "套装" + kind
            result["kind"] = kind
            if not first or (first == "套装上新" and result["roles"]):
                first = kind
            db.execute("INSERT INTO events(id,at,kind,yen,payload) VALUES(?,?,?,?,?)",
                       (item.id, now, kind, item.yen, json.dumps(result, ensure_ascii=False)))
        db.execute("""
            INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
              last_yen=excluded.last_yen, checked=excluded.checked, available=excluded.available,
              first_alert=excluded.first_alert, track=excluded.track, info=excluded.info
        """, (item.id, now, item.yen, item.yen, now, int(item.available), first,
              track, json.dumps(dataclasses.asdict(item), ensure_ascii=False)))
    return result if kind and result["roles"] else None


def report_ids(db, end):
    rows = db.execute("""SELECT id FROM events WHERE at>=? AND at<?
                         GROUP BY id ORDER BY max(seq) DESC""", (end - 86400, end))
    return [r[0] for r in rows]


def partial_window(db, start, end):
    return (int(read(db, "full_coverage_since", end)) > start
            or int(read(db, "last_full_scan", 0)) < end - 120)


def report_body(day, items, *, partial=False, unknown=0):
    lines = [f"煤炉好价 · {day} 09:00（北京时间）"]
    if partial:
        lines.append("云端监控未覆盖整个时段，可能有遗漏。")
    if unknown:
        lines.append(f"有 {unknown} 件商品暂时无法核实状态，未计入本期。")
    lines.append(f"过去 24 小时上新或降价，复查时仍在售的商品共 {len(items)} 件。")
    for confirmed, label in ((True, "已确认目标角色"), (False, "角色未明确的套装（仅日报）")):
        section = [item for item in items if bool(item["roles"]) == confirmed]
        if section:
            lines.extend(["", f"【{label}】{len(section)} 件"])
        for result in section:
            lines.extend(["", result["title"], f'{result["yen"]:,} 日元 · 总价约 ¥{result["total"]}',
                          result["url"]])
    return "\n".join(lines)
