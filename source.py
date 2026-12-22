import asyncio
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal

import httpx
from mercapi import Mercapi
from mercapi.requests.search import SearchRequestData as Search

from rules import Listing
from store import CHINA, put, read

ECB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ITEM_ID = re.compile(r"m\d{8,14}")


async def exchange(db):
    today = datetime.now(CHINA).date().isoformat()
    cached = read(db, "rate")
    if read(db, "checked_day") == today and cached:
        return Decimal(cached)
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(ECB)
            response.raise_for_status()
        cube = ET.fromstring(response.content).find(".//*[@time]")
        rates = {e.attrib["currency"]: Decimal(e.attrib["rate"]) for e in cube}
        rate = rates["CNY"] / rates["JPY"]
        if not Decimal("0.005") < rate < Decimal("0.5"):
            raise ValueError("汇率异常")
        with db:
            put(db, "rate", rate)
            put(db, "rate_day", cube.attrib["time"])
            put(db, "checked_day", today)
        return rate
    except Exception:
        if not cached:
            raise
        logging.warning("汇率暂不可用，沿用 %s 的价格", read(db, "rate_day"))
        return Decimal(cached)


def listing(raw):
    image = next(iter(raw.thumbnails or []), "")
    return Listing(raw.id_, raw.name, getattr(raw, "description", "") or "",
                   int(raw.price), image, raw.status in {"on_sale", "ITEM_STATUS_ON_SALE"},
                   int(raw.created.timestamp()) if raw.created else 0)


async def require_success(response):
    if response.status_code not in {404, 410}:
        response.raise_for_status()


class Market:
    def __init__(self):
        self.api = Mercapi()
        self.api._client.event_hooks["response"].append(require_success)
        self.next_time = 0
        self.lock = asyncio.Lock()

    async def call(self, func, *args, **kwargs):
        async with self.lock:
            for attempt in range(3):
                await asyncio.sleep(max(0, self.next_time - time.monotonic()))
                try:
                    async with asyncio.timeout(12):
                        result = await func(*args, **kwargs)
                    self.next_time = time.monotonic() + 0.65
                    return result
                except Exception as exc:
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    self.next_time = time.monotonic() + (120 if status in {403, 429} else 2 ** (attempt + 1))
                    if attempt == 2 or status in {403, 429}:
                        raise

    async def search(self, term):
        data = await self.call(self.api.search, term, sort_by=Search.SortBy.SORT_CREATED_TIME,
                               sort_order=Search.SortOrder.ORDER_DESC, status=[Search.Status.STATUS_ON_SALE])
        if data is None or data.items is None or not data.items and data.meta.num_found:
            raise ValueError("搜索响应缺少商品列表")
        return [listing(x) for x in data.items if ITEM_ID.fullmatch(x.id_) and
                x.status == "ITEM_STATUS_ON_SALE" and not x.is_no_price and int(x.price)>0]

    async def detail(self, key):
        data = await self.call(self.api.item, key)
        if not data or data.id_ != key or not data.status:
            raise ValueError("商品状态未知")
        return listing(data)

    async def close(self):
        await self.api._client.aclose()
