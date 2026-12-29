#!/bin/bash
# Run with sudo by the owner. Backup + rollback: ./rollback.sh (sudo)
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
TS=$(date +%Y%m%d-%H%M%S)
mkdir -p "$SRC/backup-$TS"
cp -a /etc/systemd/system/musegadget.service "$SRC/backup-$TS/" 2>/dev/null || true
ls /etc/systemd/system/musegadget.service.d/ > "$SRC/backup-$TS/dropins.txt" 2>/dev/null || echo none > "$SRC/backup-$TS/dropins.txt"
install -d -m 755 /opt/musegadget/subscribe
install -m 644 "$SRC/musegadget_subscribe.py" /opt/musegadget/subscribe/musegadget_subscribe.py
install -d -m 755 /etc/systemd/system/musegadget.service.d
cat > /etc/systemd/system/musegadget.service.d/subscribe.conf << UNIT
[Service]
ExecStart=
Environment=MUSEGADGET_SUBSCRIBE_CONFIG=$SRC/config.json
Environment=MUSEGADGET_SUBSCRIBE_DIR=$SRC/data
Environment=MUSEGADGET_RUN_AS=${SUDO_USER:-}
ExecStart=/opt/musegadget/venv/bin/python /opt/musegadget/subscribe/musegadget_subscribe.py
UNIT
systemctl daemon-reload
systemctl restart musegadget.service
sleep 3
systemctl status musegadget.service --no-pager -l | head -n 20
journalctl -u musegadget.service -n 30 --no-pager | grep -i subscribe || true
echo "backup: $SRC/backup-$TS"
