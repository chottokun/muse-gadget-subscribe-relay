#!/bin/bash
set -euo pipefail
systemctl restart musegadget.service
sleep 3
systemctl is-active musegadget.service
