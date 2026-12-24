import asyncio
import hashlib
import hmac
import logging
import os
import smtplib
import ssl
import time
from datetime import datetime
from email.message import EmailMessage
from email.headerregistry import Address

from rules import candidate, classify, quote
from source import exchange
from store import (CHINA, day_window, lookup, partial_window, put, read, record,
                   report_body, report_ids, resume_tracking, unpack)


class DeliveryUncertain(Exception):
    """The server may already have accepted the message."""


def deliver(email, day, body):
    message = EmailMessage()
    message["Subject"] = f"煤炉好价日报 · {day}"
    sender = os.environ["SMTP_FROM"]
    message["From"] = Address(display_name="好价bot", addr_spec=sender)
    message["To"] = email
    message.set_content(body)
    smtp = smtplib.SMTP_SSL(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "465")),
                            timeout=20, context=ssl.create_default_context())
    try:
        smtp.login(os.environ.get("SMTP_USER", sender), os.environ["SMTP_PASSWORD"])
        try:
            smtp.send_message(message)
        except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError):
            raise
        except Exception as exc:
            # A disconnect after DATA can hide a successful SMTP acknowledgement.
            raise DeliveryUncertain() from exc
    finally:
        # A failed QUIT after acceptance must never trigger another delivery.
        try:
            smtp.close()
        except OSError:
            pass


def mail_ready(user, email):
    if user != "owner" or not email or not all(os.getenv(k) for k in ("SMTP_FROM", "SMTP_HOST", "SMTP_PASSWORD")):
        return False
    digest = hashlib.sha256(email.encode()).hexdigest()
    pin = os.getenv("REPORT_RECIPIENT_SHA256", "").lower()
    return pin.isascii() and hmac.compare_digest(digest, pin)


class Monitor:
    def __init__(self, db, config, market):
        self.db, self.config, self.market = db, config, market
        self.options = config["monitor"]
        self.clients = set()
        self.rate = None
        self.last_update = 0
        self.searches_ok = 0
        self.failures = 0
        self.new_events = 0
        self.refresh_after = 0
        resume_tracking(db, config, int(time.time()))
        if not read(db, "started"):
            with db:
                put(db, "started", int(time.time()))

    def status(self):
        return {"lastUpdate": self.last_update, "searchesOk": self.searches_ok,
                "searchesTotal": len(self.options["search"]), "retrying": self.failures > 0}

    async def rates(self):
        now = time.time()
        if self.rate is None or now >= self.refresh_after:
            self.rate = await exchange(self.db)
            self.refresh_after = now + 600
        return self.rate

    def save(self, item, **kwargs):
        event = record(self.db, item, int(time.time()), self.rate, self.config, **kwargs)
        if event:
            self.new_events += 1
            logging.info("%s %s 总价 ¥%s %s", event["kind"], event["title"], event["total"], event["url"])
            for queue in tuple(self.clients):
                if not queue.full():
                    queue.put_nowait(event)

    async def scan(self):
        await self.rates()
        merged = {}
        complete = []
        for term in self.options["search"]:
            try:
                items = await self.market.search(term)
            except Exception as exc:
                logging.warning("检索失败 %s %s", term, type(exc).__name__)
                continue
            key = "seed:" + term
            first = not read(self.db, key)
            for item in items:
                if candidate(item.title):
                    merged[item.id] = (item, first and merged.get(item.id, (None, True))[1])
            complete.append(key)
        if not complete:
            self.searches_ok = 0
            raise RuntimeError("全部搜索失败")
        before = self.new_events
        ordered = sorted(merged.values(), key=lambda pair: pair[0].created, reverse=True)
        for item, first in ordered:
            old = lookup(self.db, item.id)
            if old and old["last_yen"] == item.yen and unpack(old).title == item.title:
                continue
            # Fetch full details for new listings. During initial seeding, spread
            # ambiguous listing checks over later ticks to keep the feed responsive.
            need_detail = not first or classify(item, self.config) is not None
            pending = not need_detail
            if need_detail:
                try:
                    item = await self.market.detail(item.id)
                except Exception as exc:
                    logging.warning("详情暂不可用 %s %s", item.id, type(exc).__name__)
                    pending = True
                    if old:
                        continue
            self.save(item, baseline=first, pending=pending)
        self.searches_ok = len(complete)
        self.failures = 0
        self.last_update = int(time.time())
        with self.db:
            if self.searches_ok == len(self.options["search"]):
                previous = int(read(self.db, "last_full_scan", 0))
                if self.last_update - previous > 120 or not read(self.db, "full_coverage_since"):
                    put(self.db, "full_coverage_since", self.last_update)
                put(self.db, "last_full_scan", self.last_update)
            else:
                put(self.db, "full_coverage_since", self.last_update)
            for key in complete:
                put(self.db, key, self.last_update)
        logging.info("查询 %d/%d，候选 %d，新增事件 %d，汇率日期 %s",
                     len(complete), len(self.options["search"]), len(merged),
                     self.new_events - before, read(self.db, "rate_day"))

    async def recheck(self):
        now = int(time.time())
        rows = self.db.execute("""
            SELECT id FROM products WHERE available=1 AND first_at>=?
            AND ((track=1 AND checked<=?) OR (track IN (2,3) AND checked<=?))
            ORDER BY checked LIMIT ?
        """, (now - self.options["recheck_days"] * 86400,
              now - self.options["recheck_seconds"], now - 25, self.options["recheck_batch"])).fetchall()
        for row in rows:
            try:
                current = await self.market.detail(row["id"])
            except Exception as exc:
                logging.warning("复查失败 %s %s", row["id"], type(exc).__name__)
                with self.db:
                    self.db.execute("UPDATE products SET checked=? WHERE id=?", (now, row["id"]))
                continue
            self.save(current, baseline=lookup(self.db, row["id"])["track"] == 3)

    async def reports(self, now, send=deliver):
        start, end = day_window(now)
        if int(read(self.db, "started")) >= end:
            return
        pending = self.db.execute("""
            SELECT email FROM recipients
            WHERE user='owner' AND since < ? AND email <> '' AND NOT EXISTS
            (SELECT 1 FROM reports WHERE reports.email=recipients.email AND cutoff=?)
        """, (end, end)).fetchone()
        if not pending or not mail_ready("owner", pending["email"]):
            return
        email = pending["email"]
        retry = int(read(self.db, "report_retry", 0))
        if end < retry and now < retry:
            return
        ids = report_ids(self.db, end)
        partial = partial_window(self.db, start, end)
        if ids:
            await self.rates()
        valid = []
        unknown = 0
        for key in ids:
            for attempt in range(2):
                try:
                    item = await self.market.detail(key)
                    result = quote(item, self.rate, self.config)
                    if result:
                        result["title"] = " ".join(result["title"].split())[:200]
                        valid.append(result)
                    break
                except Exception as exc:
                    if attempt:
                        unknown += 1
                        logging.warning("日报排除状态未知的 %s %s", key, type(exc).__name__)
        day = datetime.fromtimestamp(end, CHINA).date().isoformat()
        body = report_body(day, valid, partial=partial, unknown=unknown)
        # Recheck consent after all network requests. Commit the unique claim
        # before SMTP, so a restart cannot resend an accepted message.
        if not mail_ready("owner", email):
            return
        with self.db:
            claimed = self.db.execute("""
                INSERT OR IGNORE INTO reports(email,cutoff,sent)
                SELECT email,?,NULL FROM recipients WHERE user='owner' AND email=? AND since<?
            """, (end, email, end)).rowcount
        if not claimed:
            return
        try:
            await asyncio.to_thread(send, email, day, body)
        except DeliveryUncertain:
            logging.error("日报 %s 投递结果未知，暂停本期重发，请核实已发送邮件", day)
        except Exception as exc:
            with self.db:
                self.db.execute("DELETE FROM reports WHERE email=? AND cutoff=? AND sent IS NULL", (email, end))
                failures = int(read(self.db, "report_failures", 0)) if retry > end else 0
                delay = 60 * 2 ** min(failures, 5)
                put(self.db, "report_failures", failures + 1)
                put(self.db, "report_retry", min(end + 86400, now + delay))
            logging.warning("日报发送失败，%s 秒后重试 %s", delay, type(exc).__name__)
        else:
            with self.db:
                self.db.execute("UPDATE reports SET sent=? WHERE email=? AND cutoff=?", (now, email, end))
            logging.info("日报 %s 已提交，符合条件 %s 件，状态未知 %s 件", day, len(valid), unknown)

    async def loop(self):
        while True:
            start = time.monotonic()
            try:
                await self.scan()
                await self.recheck()
                self.failures = 0
            except Exception as exc:
                self.searches_ok = 0
                self.failures += 1
                logging.error("采集失败 %s", type(exc).__name__)
            interval = self.options["interval_seconds"] * 2 ** min(self.failures, 4)
            await asyncio.sleep(max(1, interval - (time.monotonic() - start)))

    async def daily(self):
        while True:
            try:
                await self.reports(int(time.time()))
            except Exception as exc:
                logging.error("日报任务失败 %s", type(exc).__name__)
            await asyncio.sleep(60 - time.time() % 60)
