"""Update only the known service modules. Runs locally in Azure VM Run Command."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import base64
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

MODULES = ("invites.py", "rules.py", "server.py", "store.py", "monitor.py")


def fingerprint(data):
    return sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def replace(path, data):
    temp = path.with_suffix(".py.installing")
    with temp.open("xb") as f:
        f.write(data)
    temp.chmod(0o644)
    os.replace(temp, path)


def restart():
    subprocess.run(["systemctl", "restart", "mercari-watch.service"], check=True, timeout=55)
    http = build_opener(ProxyHandler({}))
    for _ in range(20):
        try:
            with http.open("http://127.0.0.1:8787/settings", timeout=2):
                pass
        except HTTPError as exc:
            if exc.code == 401:
                subprocess.run(["systemctl", "is-active", "--quiet", "mercari-watch.service"], check=True)
                return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("Service unavailable")


def install(bundle, app, database, backups, reload_service=restart):
    if set(bundle) != set(MODULES):
        raise ValueError("Wrong manifest")
    changes = {}
    for name in MODULES:
        path = app / name
        if path.is_symlink():
            raise ValueError("Unexpected link")
        old = path.read_bytes() if path.is_file() else None
        new = base64.b64decode(bundle[name]["content"], validate=True)
        compile(new, name, "exec")
        if old is not None and fingerprint(old) == fingerprint(new):
            continue
        previous = bundle[name]["previous"]
        if (None if old is None else fingerprint(old)) not in (previous if isinstance(previous, list) else [previous]):
            raise ValueError("Server version differs")
        changes[name] = new
    if not changes:
        return "already-current"
    if not database.is_file() or database.is_symlink():
        raise ValueError("Expected deployed database")
    backups.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=backups, prefix="release-"))
    for name in changes:
        source = app / name
        if source.exists():
            shutil.copy2(source, backup / name)
    with closing(sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(backup / "watch.db")) as snapshot:
            source.backup(snapshot)
            if snapshot.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Invalid backup")
            snapshot.execute("SELECT user FROM recipients LIMIT 1")
    written = []
    try:
        for name, content in changes.items():
            replace(app/name, content)
            written.append(name)
        reload_service()
    except Exception:
        for name in reversed(written):
            old = backup / name
            if old.is_file():
                replace(app/name, old.read_bytes())
            else:
                (app/name).unlink()
        if written:
            reload_service()
        raise
    return "installed"


if __name__ == "__main__":
    import fcntl
    import gzip
    import sys

    os.umask(0o077)
    with open("/run/lock/mercari-watch-update.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        payload = json.loads(gzip.decompress(base64.b64decode(sys.argv[1], validate=True)))
        try:
            result = install(payload, Path("/opt/mercari-watch"), Path("/var/lib/mercari-watch/watch.db"),
                             Path("/var/backups/mercari-watch"))
        except Exception as exc:
            import traceback
            line = next(frame.lineno for frame in reversed(traceback.extract_tb(exc.__traceback__)) if frame.filename == __file__)
            print("WATCH-ERROR", type(exc).__name__, line, flush=True)
            raise SystemExit(1) from None
        print("WATCH-UPDATE-" + result)
