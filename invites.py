"""Issue a private Windows package locally, and register only its digest over SSH."""
import argparse
import base64
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from urllib.parse import urlsplit
from zipfile import ZipFile


TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")
LIFETIME = 7 * 86400


def digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def register(db, name, invitation):
    if not NAME.fullmatch(name) or len(invitation) != 32:
        raise ValueError("Invalid subscription")
    with db:
        db.execute("""INSERT INTO subscriptions(name,user,invitation,expires)
                      VALUES(?,?,?,?)""",
                   (name, "friend:" + secrets.token_hex(16), invitation, int(time.time()) + LIFETIME))


def activate(db, invite, device=None):
    """One winner, even across processes. A lost response is retryable only on its device."""
    if not isinstance(invite, str) or not TOKEN.fullmatch(invite):
        raise ValueError("Invalid invitation")
    if device is None:
        key = secrets.token_urlsafe(32)
    else:
        if not isinstance(device, str) or not TOKEN.fullmatch(device):
            raise ValueError("Invalid device")
        raw = hmac.digest(invite.encode("ascii"), b"MercariWatch/device/" + device.encode("ascii"), "sha256")
        key = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    invitation, bearer = digest(invite), digest(key)
    now = int(time.time())
    row = db.execute("SELECT bearer FROM subscriptions WHERE invitation=? AND expires>?",
                     (invitation, now)).fetchone()
    if not row:
        return None
    if row[0] is None:
        with db:
            changed = db.execute("""UPDATE subscriptions SET bearer=?
                                    WHERE invitation=? AND expires>? AND bearer IS NULL""",
                                 (bearer, invitation, now))
            if changed.rowcount:
                return key
        # Another process claimed it first. Only an identical device retry can succeed.
        row = db.execute("SELECT bearer FROM subscriptions WHERE invitation=?", (invitation,)).fetchone()
    if device and row and row[0] and hmac.compare_digest(row[0], bearer):
        return key
    return None


def subscriber(db, header):
    if not header.startswith("Bearer ") or not TOKEN.fullmatch(header[7:]):
        return None
    row = db.execute("SELECT user FROM subscriptions WHERE bearer=?", (digest(header[7:]),)).fetchone()
    return row[0] if row else None


def revoke(db, name):
    with db:
        db.execute("DELETE FROM recipients WHERE user IN (SELECT user FROM subscriptions WHERE name=?)",
                   (name,))
        return bool(db.execute("DELETE FROM subscriptions WHERE name=?", (name,)).rowcount)


def administer(path, request):
    # Open the existing service database only. Deployment creates the table on startup.
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
    try:
        name = request["name"]
        if request["action"] == "issue":
            register(db, name, bytes.fromhex(request["digest"]))
        elif request["action"] == "revoke" and NAME.fullmatch(name):
            if not revoke(db, name):
                raise SystemExit("No subscription with this name.")
        else:
            raise ValueError("Invalid action")
    except sqlite3.IntegrityError:
        raise SystemExit("Name already exists. Choose a different name or revoke it first.") from None
    finally:
        db.close()


def remote(target, identity, request):
    if not target or target.startswith("-") or not re.fullmatch(r"[\w.@-]+", target, re.ASCII):
        raise ValueError("Invalid SSH target")
    command = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
    if identity:
        command.extend(["-o", "IdentitiesOnly=yes", "-i", str(identity)])
    command += [target, "cd /opt/mercari-watch && sudo -n -u mercari-watch .venv/bin/python invites.py administer"]
    subprocess.run(command, input=json.dumps(request), text=True, check=True)


def package(exe, output, address, name, target, identity, *, register=None):
    if exe.suffix.lower() != ".exe" or not exe.is_file():
        raise ValueError("Expected the Windows client executable")
    uri = urlsplit(address)
    if (uri.scheme != "https" or not uri.hostname or uri.username is not None or uri.path not in ("", "/")
            or uri.query or uri.fragment or "\\" in address or any(c.isspace() for c in address)):
        raise ValueError("Expected HTTPS service origin")
    if uri.port == 0:
        raise ValueError("Invalid service port")
    if not NAME.fullmatch(name):
        raise ValueError("Invalid package name")
    invite = secrets.token_urlsafe(32)
    output.mkdir(parents=True, exist_ok=True)
    path = output / f"MercariWatch-{name}.zip"
    file = path.open("xb")
    try:
        with file:
            with ZipFile(file, "w") as archive:
                archive.write(exe, "MercariWatch.exe")
                archive.writestr("subscription.json", json.dumps({"address": address.rstrip("/"), "invite": invite}))
        request = {"action": "issue", "name": name, "digest": digest(invite).hex()}
        if register is None:
            remote(target, identity, request)
        else:
            register(request)
    except BaseException:
        path.unlink()
        raise
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("administer", help="run on the service host only")
    for action in ("issue", "revoke"):
        command = commands.add_parser(action)
        command.add_argument("name", help="unique short alias, ASCII letters, numbers, - or _")
        command.add_argument("--target", required=True, help="SSH login or existing SSH alias")
        command.add_argument("--identity", type=Path, help="SSH identity file, if needed")
        if action == "issue":
            command.add_argument("--exe", type=Path, required=True)
            command.add_argument("--address", required=True, help="HTTPS service origin")
            command.add_argument("--output", type=Path, default=Path("dist/friends"))
    args = parser.parse_args()
    if args.action == "administer":
        administer(Path("/var/lib/mercari-watch/watch.db"), json.load(sys.stdin))
    elif args.action == "issue":
        path = package(args.exe, args.output, args.address, args.name, args.target, args.identity)
        print(f"Private package (activate within 7 days): {path}")
    elif NAME.fullmatch(args.name):
        remote(args.target, args.identity, {"action": "revoke", "name": args.name})
        print("Revoked.")
    else:
        parser.error("Invalid name")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, sqlite3.Error) as exc:
        raise SystemExit(f"Operation failed ({type(exc).__name__}).") from None
