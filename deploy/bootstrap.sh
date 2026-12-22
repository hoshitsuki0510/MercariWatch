#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=3 update
apt-get -o Acquire::Retries=3 install -y python3-venv caddy
id mercari-watch >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin mercari-watch
install -d -m 755 /opt/mercari-watch
cd /opt/mercari-watch
base64 -d <<'ARCHIVE' | tar -xzf -
__FILES__
ARCHIVE
python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
if [ ! -f /etc/mercari-watch.env ]; then
python3 - <<'PY'
import json, secrets, os
fd=os.open("/etc/mercari-watch.env",os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'w') as env:
    env.write("WATCH_USERS='"+json.dumps({"owner":secrets.token_urlsafe(32)})+"'\n")
PY
fi
cat >/etc/systemd/system/mercari-watch.service <<'UNIT'
[Unit]
Description=Mercari Watch
After=network-online.target
Wants=network-online.target
[Service]
User=mercari-watch
WorkingDirectory=/opt/mercari-watch
EnvironmentFile=/etc/mercari-watch.env
StateDirectory=mercari-watch
Environment=WATCH_DATA=/var/lib/mercari-watch
ExecStart=/opt/mercari-watch/.venv/bin/python /opt/mercari-watch/server.py
Restart=on-failure
RestartSec=15
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/caddy/Caddyfile <<'CADDY'
__FQDN__ {
    reverse_proxy 127.0.0.1:8787
}
CADDY
systemctl daemon-reload
systemctl enable --now mercari-watch
systemctl enable --now caddy
systemctl reload caddy
