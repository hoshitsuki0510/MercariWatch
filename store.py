import dataclasses
import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from rules import Listing, quote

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


def record(db, item, now, rate, config, *, baseline=False, pending=False):
    """Commit the observation and alert together, then publish only a new event."""
    # A search summary can omit bundle details or a sale. Wait for a full listing.
    result = None if pending else quote(item, rate, config)
    with db:
        old = lookup(db, item.id)
        first = old["first_alert"] if old else None
        kind = None
        first_seen = int(read(db, "started", now))
        initial = baseline or (0 < item.created < first_seen)
        if result and result["ok"]:
            if not old and not initial:
                kind = "上新"
            elif old and old["track"] == 2 and not initial and not first:
                kind = "上新"
            elif old and old["last_yen"] > item.yen and first != "上新" and old["track"] == 1:
                kind = "降价"
        # 0: silent, 1: watch reductions, 2/3: pending details for new/seeded items.
        track = 0
        if pending:
            track = 3 if initial or (old and old["track"] == 3) else 2
        elif result and first != "上新" and kind != "上新":
            watched = old and old["track"] == 1
            newly_priced = not old or old["track"] in (2, 3)
            if watched or (newly_priced and not result["ok"]) or first == "降价":
                track = 1
        if old and not old["available"]:
            kind = None
        if kind:
            result["kind"] = kind
            db.execute("INSERT INTO events(id,at,kind,yen,payload) VALUES(?,?,?,?,?)",
                       (item.id, now, kind, item.yen, json.dumps(result, ensure_ascii=False)))
        db.execute("""
            INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
              last_yen=excluded.last_yen, checked=excluded.checked, available=excluded.available,
              first_alert=excluded.first_alert, track=excluded.track, info=excluded.info
        """, (item.id, now, item.yen, item.yen, now, int(item.available), first or kind,
              track, json.dumps(dataclasses.asdict(item), ensure_ascii=False)))
    return result if kind else None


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
    lines.append(f"过去 24 小时的提醒中，复查时确认仍在售且符合预算的商品共 {len(items)} 件。")
    for result in items:
        lines.extend(["", result["title"], f'{result["count"]} 张 · 每张 ¥{result["unit"]} · 整套 ¥{result["total"]}',
                      result["url"]])
    return "\n".join(lines)
