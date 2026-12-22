"""Compatibility for existing private subscriptions. New clients use the public feed."""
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


TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")


def digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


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
        if request["action"] == "revoke" and NAME.fullmatch(name):
            if not revoke(db, name):
                raise SystemExit("No subscription with this name.")
        else:
            raise ValueError("Invalid action")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("administer", help="run on the service host only")
    command = commands.add_parser("revoke", help="revoke a legacy subscription")
    command.add_argument("name", help="legacy subscription alias")
    command.add_argument("--target", required=True, help="SSH login or existing SSH alias")
    command.add_argument("--identity", type=Path, help="SSH identity file, if needed")
    args = parser.parse_args()
    if args.action == "administer":
        administer(Path("/var/lib/mercari-watch/watch.db"), json.load(sys.stdin))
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
