#!/bin/bash
set -euo pipefail
rm -f /etc/systemd/system/musegadget.service.d/subscribe.conf
systemctl daemon-reload
systemctl restart musegadget.service
sleep 3
systemctl status musegadget.service --no-pager -l | head -n 20
