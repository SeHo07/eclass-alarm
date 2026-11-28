#!/usr/bin/env bash
# 오라클(우분투) 서버에 eclass-alarm 설치: curl -fsSL https://raw.githubusercontent.com/SeHo07/eclass-alarm/main/deploy/install.sh | bash
set -euo pipefail
REPO=https://github.com/SeHo07/eclass-alarm.git
DIR=/opt/eclass-alarm
DATA=/var/lib/eclass-alarm
ENVF=/etc/eclass-alarm/env

echo "▶ 1/5 패키지 설치 (python, git, 한국어 OCR)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git python3-venv tesseract-ocr tesseract-ocr-kor >/dev/null

echo "▶ 2/5 메모리 보강 (1GB 서버면 스왑 2GB 추가)"
if [ "$(free -m | awk '/Mem:/{print $2}')" -lt 2000 ] && ! sudo swapon --show | grep -q .; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "▶ 3/5 코드 받기"
id eclass >/dev/null 2>&1 || sudo useradd -r -m -d "$DATA" -s /usr/sbin/nologin eclass
if [ -d "$DIR/.git" ]; then sudo git -C "$DIR" pull -q; else sudo git clone -q "$REPO" "$DIR"; fi
sudo chown -R eclass: "$DIR" "$DATA"
sudo -u eclass python3 -m venv "$DIR/.venv"
sudo -u eclass "$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

echo "▶ 4/5 비밀값 입력 (입력한 값은 이 서버에만 저장, 화면에 안 보임)"
sudo mkdir -p /etc/eclass-alarm
if ! sudo test -f "$ENVF"; then
  read -rp  "  이클래스 아이디(학번): " ID </dev/tty
  read -rsp "  이클래스 비밀번호: " PW </dev/tty; echo
  read -rsp "  텔레그램 봇 토큰: " TK </dev/tty; echo
  read -rp  "  텔레그램 Chat ID: " CI </dev/tty
  printf 'ECLASS_ID=%s\nECLASS_PW=%s\nTG_BOT_TOKEN=%s\nTG_CHAT_ID=%s\nRUN_FOREVER=1\nSTATE_PATH=%s/state.json\n' \
    "$ID" "$PW" "$TK" "$CI" "$DATA" | sudo tee "$ENVF" >/dev/null
  sudo chmod 600 "$ENVF"
else
  echo "  (이미 저장된 값 사용 — 바꾸려면: sudo nano $ENVF 후 sudo systemctl restart eclass-alarm)"
fi

echo "▶ 5/5 서비스 등록 (재부팅해도 자동 실행 + 10분마다 자동 업데이트)"
sudo cp "$DIR/deploy/eclass-alarm.service" "$DIR/deploy/eclass-alarm-update.service" "$DIR/deploy/eclass-alarm-update.timer" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now eclass-alarm.service eclass-alarm-update.timer >/dev/null
sleep 5
if systemctl is-active --quiet eclass-alarm; then
  echo "✅ 설치 완료! 텔레그램에 '🟢 서버에서 봇 시작'이 오면 성공"
  echo "   상태: sudo systemctl status eclass-alarm   로그: sudo journalctl -u eclass-alarm -f"
else
  echo "❌ 시작 실패. 로그:"; sudo journalctl -u eclass-alarm -n 30 --no-pager
fi
