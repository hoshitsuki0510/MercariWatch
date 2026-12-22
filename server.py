import argparse
import asyncio
import hmac
import json
import logging
import os
from pathlib import Path
import re
import time
import tomllib

from aiohttp import WSMsgType, web
from invites import activate, subscriber
from monitor import Monitor, mail_ready
from source import Market
from store import connect, day_window, partial_window, report_ids

ROOT = Path(__file__).resolve().parent
USER = web.RequestKey("user", str)
PUBLIC_LIMIT = 64
PUBLIC_QUEUE = 32
PREVIEW_INTERVAL = 5
FEED_INTERVAL = 25
PRODUCT_FIELDS = ("id", "kind", "title", "unit", "total", "count", "image", "url")


def public_product(event):
    # The shared monitor may add private fields or other message types in future.
    if (not isinstance(event, dict) or event.get("kind") not in ("上新", "降价", "联机测试")
            or not isinstance(event.get("id"), str) or not event["id"]):
        return None
    return {field: event[field] for field in PRODUCT_FIELDS if type(event.get(field)) in (str, int)}


def app_for(watch, users):
    async def activation(request):
        if request.headers.get("Origin"):
            raise web.HTTPForbidden()
        try:
            body = await request.json()
            key = activate(watch.db, body["invite"], body.get("device"))
        except (TypeError, KeyError, ValueError, RecursionError):
            raise web.HTTPBadRequest()
        if not key:
            raise web.HTTPUnauthorized()
        return web.json_response({"key": key}, headers={"Cache-Control": "no-store"})

    @web.middleware
    async def auth(request, handler):
        if handler is activation or handler is public_stream:
            return await handler(request)
        header = request.headers.get("Authorization", "")
        for user, token in users.items():
            if hmac.compare_digest(header.encode(), ("Bearer " + token).encode()):
                request[USER] = user
                return await handler(request)
        user = subscriber(watch.db, header)
        if user and user not in users:
            request[USER] = user
            return await handler(request)
        raise web.HTTPUnauthorized()

    def active(request):
        return request[USER] in users or subscriber(watch.db, request.headers["Authorization"]) == request[USER]

    async def settings(request):
        user = request[USER]
        if request.method == "PUT":
            try:
                email = (await request.json())["email"].strip()
            except (TypeError, AttributeError, KeyError, ValueError):
                raise web.HTTPBadRequest()
            if email and (len(email) > 254 or not re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", email, re.ASCII)):
                raise web.HTTPBadRequest()
            if not active(request):
                raise web.HTTPUnauthorized()
            with watch.db:
                watch.db.execute("""INSERT INTO recipients VALUES(?,?,?)
                    ON CONFLICT(user) DO UPDATE SET email=excluded.email,since=excluded.since
                    WHERE recipients.email <> excluded.email""", (user, email, int(time.time())))
        row = watch.db.execute("SELECT email FROM recipients WHERE user=?", (user,)).fetchone()
        email = row[0] if row else ""
        return web.json_response({"email": email, "mail": mail_ready(user, email),
                                  "digestEvents": user == "owner", **watch.status()},
                                 headers={"Cache-Control": "no-store"})

    async def digest_events(request):
        # This is a daily report input, never a replay of the live stream.
        if request[USER] != "owner" or request.headers.get("Origin"):
            raise web.HTTPForbidden()
        start, end = day_window(int(time.time()))
        if request.query.getall("cutoff", []) != [str(end)]:
            raise web.HTTPBadRequest()
        recipient = watch.db.execute(
            "SELECT email FROM recipients WHERE user=? AND email<>'' AND since<?",
            (request[USER], end)).fetchone()
        if not recipient or mail_ready(request[USER], recipient[0]):
            raise web.HTTPConflict()
        partial = partial_window(watch.db, start, end)
        return web.json_response({"cutoff": end, "ids": report_ids(watch.db, end),
                                  "partial": partial}, headers={"Cache-Control": "no-store"})

    public_clients = 0

    async def public_stream(request):
        nonlocal public_clients
        if "Origin" in request.headers:
            raise web.HTTPForbidden()
        if public_clients >= PUBLIC_LIMIT:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "30"})
        # Reserve the slot before the first await, even during the upgrade handshake.
        public_clients += 1
        try:
            return await stream(request, public=True)
        finally:
            public_clients -= 1

    async def stream(request, *, public=False):
        if request.headers.get("Origin"):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=1024, compress=not public)
        await ws.prepare(request)
        queue = asyncio.Queue(PUBLIC_QUEUE if public else 100)
        watch.clients.add(queue)

        async def push():
            while not ws.closed:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=FEED_INTERVAL)
                except TimeoutError:
                    # The desktop client also expects a data frame while idle.
                    event = {} if public else watch.status()
                else:
                    if public:
                        event = public_product(event)
                        if event is None:
                            continue
                if not public and not active(request):
                    break
                await asyncio.wait_for(ws.send_json(event), 10)

        task = asyncio.create_task(push())
        task.add_done_callback(lambda _: asyncio.create_task(ws.close()))
        next_preview = 0
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT or message.data != "test":
                    break
                if public:
                    now = time.monotonic()
                    if now < next_preview:
                        continue
                    next_preview = now + PREVIEW_INTERVAL
                # Only the requesting connection sees the sample. Never persist it.
                if not queue.full():
                    queue.put_nowait({
                        "id": "m56978893075", "kind": "联机测试",
                        "title": "历史样例 · maimai DX GOLD PASS ソルト",
                        "unit": "53.96", "total": "53.96", "count": 1,
                        "image": "https://static.mercdn.net/thumb/item/jpeg/m56978893075_1.jpg?1795072763",
                    })
        finally:
            watch.clients.discard(queue)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return ws

    app = web.Application(middlewares=[auth], client_max_size=2048)
    app.router.add_post("/activate", activation)
    app.router.add_get("/settings", settings)
    app.router.add_put("/settings", settings)
    app.router.add_get("/digest-events", digest_events)
    app.router.add_get("/live", stream)
    app.router.add_get("/public/live", public_stream, allow_head=False)
    return app


async def main(args):
    config = tomllib.loads((ROOT / "watch.toml").read_text(encoding="utf-8"))
    data = Path(os.getenv("WATCH_DATA", ROOT / "data"))
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = connect(data / "watch.db")
    market = Market()
    watch = Monitor(db, config, market)
    runner = None
    try:
        if args.scan:
            for i in range(args.scan):
                start = time.monotonic()
                await watch.scan()
                await watch.recheck()
                if i + 1 < args.scan:
                    await asyncio.sleep(max(0, config["monitor"]["interval_seconds"] - (time.monotonic() - start)))
            return
        users = json.loads(os.environ.get("WATCH_USERS", "{}"))
        if not users or not isinstance(users, dict) or any(not isinstance(v, str) or len(v) < 32 for v in users.values()) or len(set(users.values())) != len(users):
            raise SystemExit("请通过 WATCH_USERS 配置独立的接收密钥，每个至少 32 字符")
        runner = web.AppRunner(app_for(watch, users), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 8787).start()
        await asyncio.gather(watch.loop(), watch.daily())
    finally:
        if runner:
            await runner.cleanup()
        await market.close()
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", type=int, help="只采集指定轮数，不启动网络服务")
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
