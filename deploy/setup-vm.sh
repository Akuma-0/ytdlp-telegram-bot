#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER="$(whoami)"
cd "$APP_DIR"

echo "==> [1/6] Checking swap memory..."
if ! swapon --show | grep -q '/swapfile'; then
  if [ ! -f /swapfile ]; then
    echo "Creating 2G swapfile to prevent FFmpeg OOM kills on e2-micro..."
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
  fi
  sudo swapon /swapfile
fi

if ! grep -q '^/swapfile ' /etc/fstab; then
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

if [ ! -f /etc/sysctl.d/99-swap.conf ]; then
  echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swap.conf >/dev/null
  sudo sysctl -p /etc/sysctl.d/99-swap.conf >/dev/null || true
fi
free -h

echo "==> [2/6] Installing system packages (ffmpeg, nodejs, python3-venv, python3-pip, curl)..."
sudo apt-get update
sudo apt-get install -y ffmpeg nodejs python3-venv python3-pip curl

echo "==> [3/6] Creating Python virtual environment and installing dependencies..."
if [ ! -d "$APP_DIR/venv" ]; then
  python3 -m venv "$APP_DIR/venv"
fi
"$APP_DIR/venv/bin/pip" install --upgrade pip
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"

echo "==> [4/6] Verifying Python imports, ffmpeg, and node..."
"$APP_DIR/venv/bin/python" -c "import aiogram, yt_dlp, dotenv, telethon, curl_cffi; print('OK')"
ffmpeg -version | head -n 1
node -v

echo "==> [5/6] Installing systemd service (/etc/systemd/system/ytdlp-bot.service)..."
TMP_SERVICE="$(mktemp)"
sed -e "s|<USER>|$APP_USER|g" -e "s|<APP_DIR>|$APP_DIR|g" "$APP_DIR/deploy/ytdlp-bot.service" > "$TMP_SERVICE"
sudo cp "$TMP_SERVICE" /etc/systemd/system/ytdlp-bot.service
rm -f "$TMP_SERVICE"
sudo systemctl daemon-reload

echo "==> [6/6] Installing daily yt-dlp auto-update cron (/etc/cron.d/ytdlp-bot-update)..."
CRON_LINE="0 4 * * * root $APP_DIR/venv/bin/pip install -U 'yt-dlp[default,curl-cffi]' >/var/log/ytdlp-update.log 2>&1 && /bin/systemctl restart ytdlp-bot.service"
echo "$CRON_LINE" | sudo tee /etc/cron.d/ytdlp-bot-update >/dev/null
sudo chmod 644 /etc/cron.d/ytdlp-bot-update

mkdir -p "$APP_DIR/downloads"

if [ ! -f "$APP_DIR/.env" ]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
fi

if grep -q 'your-telegram-bot-token-here' "$APP_DIR/.env"; then
  echo ""
  echo "Setup complete! Before starting the service:"
  echo "  1. Edit $APP_DIR/.env and set your real BOT_TOKEN and ALLOWED_USER_ID."
  echo "  2. Enable and start the bot:"
  echo "     sudo systemctl enable --now ytdlp-bot"
  echo "  3. Check status & logs:"
  echo "     sudo systemctl status ytdlp-bot --no-pager"
  echo "     journalctl -u ytdlp-bot -f"
else
  sudo systemctl enable --now ytdlp-bot
  sudo systemctl restart ytdlp-bot
  sudo systemctl status ytdlp-bot --no-pager
fi
