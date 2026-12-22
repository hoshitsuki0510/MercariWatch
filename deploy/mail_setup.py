"""Install the owner's SMTP sender on the existing service. Uses Azure VM Run Command."""
import base64
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.azure_update import login, execute, response_lines
from deploy.install_mail import smtp_host

PRIVATE = ROOT.parent / "PRIVATE"
CHINA = timezone(timedelta(hours=8))


def receipt(folder):
    # Use only the address digest and the acknowledged cutoff, never a local token.
    with closing(sqlite3.connect((folder/"digest.db").as_uri()+"?mode=ro", uri=True)) as db:
        pin, = db.execute("SELECT digest FROM recipient WHERE id=1").fetchone()
        if not re.fullmatch("[0-9a-f]{64}", pin):
            raise ValueError("Recipient")
        day = datetime.now(CHINA).replace(hour=9, minute=0, second=0, microsecond=0)
        if day > datetime.now(CHINA):
            day -= timedelta(days=1)
        row = db.execute("SELECT sent FROM deliveries WHERE day=?", (day.date().isoformat(),)).fetchone()
        if row and not row[0]:
            raise ValueError("Ambiguous prior delivery")
        return pin, int(day.timestamp()), int(row[0]) if row else 0


def prepare(vm, group, name):
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    tag = secrets.token_hex(12)
    path = "/run/mercari-mail-" + tag
    lines = ["set -eu", "umask 077", "test -s /etc/mercari-watch.env",
             "test -s /var/lib/mercari-watch/watch.db",
             f"openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out {path} 2>/dev/null",
             f"systemd-run --quiet --on-active=1h /usr/bin/rm -f {path}",
             f"openssl pkey -in {path} -pubout -outform DER | base64 -w0", "echo"]
    for line in response_lines(vm, group, name, lines):
        if re.fullmatch(r"[A-Za-z0-9+/=]{500,650}", line):
            key = load_der_public_key(base64.b64decode(line, validate=True))
            if key.key_size == 3072:
                return path, key
    raise RuntimeError("Wrapping key unavailable")


def dialog_command(key, sender, record):
    if not smtp_host(sender):
        raise ValueError("Sender")
    numbers = key.public_numbers()
    prefix = []
    for name, value in (("modulus", numbers.n), ("exponent", numbers.e)):
        encoded = base64.b64encode(value.to_bytes((value.bit_length()+7)//8, "big")).decode()
        prefix.append(f"${name} = '{encoded}'")
    template = json.dumps([sender, "APP_PASSWORD", *record]).encode("ascii")
    prefix.append("$payload = '" + base64.b64encode(template).decode() + "'")
    dialog = (ROOT/"deploy/mail_dialog.ps1").read_text("utf-8-sig")
    cmd = base64.b64encode(("\n".join(prefix) + "\n" + dialog).encode("utf-16-le")).decode("ascii")
    return ["powershell.exe", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-EncodedCommand", cmd]


def setup(vm, group, name, dry=False):
    folder = Path(os.environ["LOCALAPPDATA"]) / "MercariWatch"
    record = receipt(folder)
    sender = (PRIVATE/"daily-sender.txt").read_text("utf-8-sig").strip()
    if dry:
        print("Receipt ready", bool(record[2]), flush=True)
        return
    path, key = prepare(vm, group, name)
    print("Owner input ready", flush=True)
    result = subprocess.run(dialog_command(key, sender, record), capture_output=True, timeout=3000)
    if result.returncode or not result.stdout.strip():
        print("Cancelled", flush=True)
        return 2
    wrapped = result.stdout.strip().decode("ascii")
    if not re.fullmatch(r"[A-Za-z0-9+/]{512}", wrapped):
        raise ValueError("Invalid encrypted payload")
    if receipt(folder) != record:
        raise ValueError("Receipt changed")
    helper = (ROOT/"deploy/install_mail.py").read_text("utf-8")
    lines = ["set -eu", "umask 077", "cd /opt/mercari-watch",
             f"python3 - '{path}' '{wrapped}' <<'PY'", *helper.splitlines(), "PY"]
    status = execute(vm, group, name, lines, ["WATCH-MAIL-OK", "WATCH-MAIL-LOGIN-FAILED",
                     "WATCH-MAIL-AUTH-REFUSED", "WATCH-MAIL-AUTH-TEMPORARY", "WATCH-MAIL-NETWORK-ERROR",
                     "WATCH-MAIL-SMTP-RESPONSE", "WATCH-MAIL-TLS-ERROR",
                     "WATCH-MAIL-BINDING-FAILED", "WATCH-MAIL-FORMAT-ERROR", "WATCH-MAIL-ROLLBACK", "WATCH-MAIL-ERROR"])
    print(status, flush=True)
    return 0 if status == "WATCH-MAIL-OK" else 1


def main():
    logging.disable(logging.CRITICAL)
    from azure.mgmt.compute import ComputeManagementClient
    ctx = json.loads((PRIVATE/"azure.json").read_text("utf-8-sig"))
    group, name, subscription = ctx["resourceGroupName"], ctx["name"], ctx["subscriptionId"]
    resource = f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Compute/virtualMachines/{name}"
    if resource.lower() != ctx["vmResourceId"].lower():
        raise ValueError("Profile")
    with login(ctx) as credential, ComputeManagementClient(credential, subscription) as client:
        return setup(client.virtual_machines, group, name, "--check" in sys.argv)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("Mail setup not confirmed", type(exc).__name__, getattr(exc, "status_code", ""))
        raise SystemExit(1) from None
