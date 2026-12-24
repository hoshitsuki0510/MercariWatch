"""Run after building tests/DesktopSmoke, on an interactive Windows desktop."""
import asyncio
import json
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import app_for
from store import connect


class Feed:
    def __init__(self):
        self.db = connect(":memory:")
        self.clients = set()

    def status(self):
        import time
        return {"lastUpdate": int(time.time()), "retrying": False}


async def main():
    feed = Feed()
    key = secrets.token_urlsafe(32)
    images = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "dev" / "evidence"
    images.mkdir(exist_ok=True, parents=True)
    # Simulate a confirmed address on the loopback service. No SMTP or desktop profile is used.
    with patch("server.mail_ready", side_effect=lambda user, email: email == "reader@example.org"):
        await exercise(feed, images, key, "owner")
        await exercise(feed, images, key, "friend")


async def exercise(feed, images, key, mode):
    app = app_for(feed, {"owner": key})
    if mode == "friend":
        disconnected = False

        @web.middleware
        async def drop_once(request, handler):
            nonlocal disconnected
            if request.path == "/public/live" and not disconnected:
                disconnected = True
                ws = web.WebSocketResponse()
                await ws.prepare(request)
                await ws.close()
                return ws
            return await handler(request)

        # Run before the auth middleware, which recognizes the public handler by identity.
        app.middlewares.insert(0, drop_once)
    async with TestServer(app) as server:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "channel.json").write_text(json.dumps({
                "address": str(server.make_url("/"))
            }), encoding="utf8")
            if mode == "owner":
                (folder / "digest.enabled").touch()
                (folder / "test-profile").write_text(json.dumps({
                    "address": str(server.make_url("/")), "key": key
                }), encoding="utf8")
            exe, = (ROOT / "tests/DesktopSmoke/bin/Release").rglob("DesktopSmoke.exe")
            process = await asyncio.create_subprocess_exec(str(exe), tmp, str(images), mode)
            try:
                for _ in range(200):
                    if process.returncode is not None:
                        raise RuntimeError(f"{mode} exited before receiving alerts")
                    if feed.clients and feed.db.execute("SELECT 1 FROM recipients WHERE email='reader@example.org'").fetchone():
                        break
                    await asyncio.sleep(0.1)
                for queue in list(feed.clients):
                    queue.put_nowait(feed.status())
                    # Legacy servers include unit/count. Current servers only supply totals.
                    queue.put_nowait(dict(id="m11111111111", kind="上新", title="maimai でらっくす PASS カード ソルト まとめ売り 限定デザイン コレクション",
                                          unit="49.80", total="149.40", count=3, image=""))
                    queue.put_nowait(dict(id="m56978893075", kind="降价", title="maimai DX GOLD PASS ソルト",
                                          total="53.92", yen=1200,
                                          image="https://static.mercdn.net/thumb/item/jpeg/m56978893075_1.jpg?1795072763"))
                if await asyncio.wait_for(process.wait(), 45):
                    raise RuntimeError(mode)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()


if __name__ == "__main__":
    asyncio.run(main())
