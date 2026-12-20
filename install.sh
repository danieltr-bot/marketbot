#!/bin/bash
# One-time installer for the market bot (Ubuntu/Debian). Safe to run again to update.
set -euo pipefail
REPO="https://raw.githubusercontent.com/danieltr-bot/marketbot/main"
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }

echo "== Installing (2-3 minutes) =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv curl ca-certificates tzdata >/dev/null
id marketbot >/dev/null 2>&1 || useradd --system --home /opt/marketbot --shell /usr/sbin/nologin marketbot
mkdir -p /opt/marketbot/data
curl -fsSL "$REPO/server_bot.py" -o /opt/marketbot/server_bot.py.new
python3 -m py_compile /opt/marketbot/server_bot.py.new
mv /opt/marketbot/server_bot.py.new /opt/marketbot/server_bot.py
[ -d /opt/marketbot/venv ] || python3 -m venv /opt/marketbot/venv
/opt/marketbot/venv/bin/pip install -q --upgrade yfinance feedparser
chown -R marketbot:marketbot /opt/marketbot/data

if [ ! -f /etc/marketbot.env ]; then
  # Read from the terminal, so it also works when the script is piped into bash.
  read -rsp "Paste TELEGRAM TOKEN (hidden) and press Enter: " TOKEN </dev/tty; echo
  read -rp "Paste CHAT ID and press Enter: " CHAT </dev/tty
  TOKEN="$(printf %s "$TOKEN" | tr -cd 'A-Za-z0-9:_-')"; CHAT="$(printf %s "$CHAT" | tr -cd '0-9-')"
  if ! printf 'url = "https://api.telegram.org/bot%s/getMe"\n' "$TOKEN" | curl -fsS -K - >/dev/null 2>&1; then
    echo "!! Telegram did not accept this token. Run the same command again."; exit 1
  fi
  (umask 077; printf 'TELEGRAM_TOKEN=%s\nCHAT_ID=%s\n' "$TOKEN" "$CHAT" > /etc/marketbot.env)
fi

cat > /etc/systemd/system/marketbot.service <<'UNIT'
[Unit]
Description=Market news bot
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=marketbot
WorkingDirectory=/opt/marketbot/data
EnvironmentFile=/etc/marketbot.env
Environment=DATA_DIR=/opt/marketbot/data HOME=/opt/marketbot/data PYTHONUNBUFFERED=1
ExecStart=/opt/marketbot/venv/bin/python /opt/marketbot/server_bot.py
Restart=always
RestartSec=15
NoNewPrivileges=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q marketbot
systemctl restart marketbot
sleep 8
if systemctl is-active -q marketbot; then
  echo "== OK! The bot is running. A Telegram message should arrive within about 10 minutes. =="
else
  echo "!! The bot did not start. Send Claude a photo of these lines:"
  journalctl -u marketbot -n 20 --no-pager
fi
