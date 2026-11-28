#!/usr/bin/env bash
set -euo pipefail
DIR=/opt/eclass-alarm
cd "$DIR"
sudo -u eclass git fetch -q origin main
if [ "$(sudo -u eclass git rev-parse HEAD)" != "$(sudo -u eclass git rev-parse origin/main)" ]; then
  sudo -u eclass git reset -q --hard origin/main
  sudo -u eclass "$DIR/.venv/bin/pip" install -q -r requirements.txt
  cp deploy/eclass-alarm.service deploy/eclass-alarm-update.service deploy/eclass-alarm-update.timer /etc/systemd/system/
  systemctl daemon-reload
  systemctl restart eclass-alarm
  echo "updated to $(sudo -u eclass git rev-parse --short HEAD)"
fi
