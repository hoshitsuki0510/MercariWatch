"""Run as root only on the VM. Accept a single-use encrypted configuration."""
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import smtplib
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler
from urllib.error import HTTPError


def unseal(path, sealed):
    if not re.fullmatch(r"/run/mercari-mail-[0-9a-f]{24}", path):
        raise ValueError("Path")
    try:
        data = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", path,
                               "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                               "-pkeyopt", "rsa_mgf1_md:sha256"], input=base64.b64decode(sealed, validate=True),
                              capture_output=True, check=True, timeout=10)
        return json.loads(data.stdout)
    finally:
        Path(path).unlink(missing_ok=True)


def smtp_host(sender):
    if isinstance(sender, str) and re.fullmatch(r"[\w.+-]{1,64}@(gmail|qq|163)\.com", sender, re.ASCII):
        return "smtp." + sender.split("@")[1]
    return None


def verify_sender(sender, secret):
    host = smtp_host(sender)
    if not host:
        raise ValueError("Unsupported sender")
    smtp = smtplib.SMTP_SSL(host, 465, timeout=20, context=ssl.create_default_context())
    try:
        smtp.login(sender, secret)
    finally:
        smtp.close()


def binding(db, pin, cutoff, sent):
    zone = timezone(timedelta(hours=8))
    now = datetime.now(zone)
    end = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if end > now:
        end -= timedelta(days=1)
    if int(end.timestamp()) != cutoff:
        return False
    row = db.execute("SELECT email FROM recipients WHERE user='owner'").fetchone()
    if not row or not row[0] or hashlib.sha256(row[0].encode()).hexdigest() != pin:
        return False
    if sent:
        if not cutoff <= sent <= int(time.time())+120:
            return False
        with db:
            db.execute("INSERT OR IGNORE INTO reports(email,cutoff,sent) VALUES(?,?,?)", (row[0], cutoff, sent))
    return True


def replace_file(target, data):
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".watch-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


def restart():
    subprocess.run(["systemctl", "restart", "mercari-watch.service"], check=True, timeout=50, capture_output=True)
    opener = build_opener(ProxyHandler({}))
    for _ in range(25):
        try:
            with opener.open("http://127.0.0.1:8787/settings", timeout=2):
                pass
        except HTTPError as exc:
            if exc.code == 401:
                return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("Health check")


def configure(env, backup, db, values, authenticate=verify_sender, reload_service=restart):
    if not isinstance(values, list) or len(values) != 5:
        return "FORMAT-ERROR"
    sender, password, pin, cutoff, sent = values
    if not (isinstance(pin, str) and type(cutoff) is int and type(sent) is int):
        return "FORMAT-ERROR"
    host = smtp_host(sender)
    pattern = r"[a-zA-Z0-9]{16}" if host == "smtp.gmail.com" else r"[a-zA-Z0-9_-]{8,64}"
    if not (host and isinstance(password, str) and re.fullmatch(pattern, password)
            and re.fullmatch(r"[0-9a-f]{64}", pin)):
        return "ERROR"
    if not env.is_file() or env.is_symlink():
        return "ERROR"
    old = env.read_bytes()
    if b"WATCH_USERS=" not in old:
        return "ERROR"
    try:
        authenticate(sender, password)
    except smtplib.SMTPAuthenticationError as exc:
        if exc.smtp_code in (534, 535):
            return "AUTH-REFUSED"
        return "AUTH-TEMPORARY"
    except smtplib.SMTPResponseException:
        return "SMTP-RESPONSE"
    except ssl.SSLError:
        return "TLS-ERROR"
    except (TimeoutError, ConnectionError):
        return "NETWORK-ERROR"
    except Exception:
        return "LOGIN-FAILED"
    if not binding(db, pin, cutoff, sent):
        return "BINDING-FAILED"
    settings = dict(SMTP_HOST=host, SMTP_PORT="465", SMTP_FROM=sender, SMTP_USER=sender,
                    SMTP_PASSWORD=password, REPORT_RECIPIENT_SHA256=pin)
    keep = [line for line in old.splitlines() if line.partition(b"=")[0].strip().decode() not in settings]
    new = b"\n".join(keep) + b"\n" + "".join(f"{k}={v}\n" for k, v in settings.items()).encode()
    backup.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(dir=backup, prefix="mail-"))
    replace_file(dest / "service.env", old)
    replace_file(env, new)
    try:
        reload_service()
    except Exception:
        replace_file(env, old)
        reload_service()
        return "ROLLBACK"
    return "OK"


def main():
    import fcntl
    os.umask(0o077)
    with open("/run/lock/mercari-watch-update.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = unseal(*sys.argv[1:])
        with closing(sqlite3.connect("file:/var/lib/mercari-watch/watch.db?mode=rw", uri=True)) as db:
            return configure(Path("/etc/mercari-watch.env"), Path("/var/backups/mercari-watch"), db, data)


if __name__ == "__main__":
    try:
        print("WATCH-MAIL-" + main())
    except Exception:
        print("WATCH-MAIL-ERROR")
