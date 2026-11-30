# Deploying to Google Cloud Always Free (`e2-micro` Ubuntu 24.04)

This guide deploys your personal Telegram media downloader bot on a Google Compute Engine **`e2-micro`** VM so it stays online 24/7 inside the Google Cloud Always Free tier.

---

## 1. Create Your Telegram Bot & Get Your User ID

1. Open Telegram and message **[@BotFather](https://t.me/BotFather)**:
   - Send `/newbot`, choose a name and username, and copy the **Bot Token**.
2. Open Telegram and message **[@userinfobot](https://t.me/userinfobot)** (or `@raw_data_bot`):
   - Copy your numeric **User ID** (`Id`). The bot strictly ignores all messages and button taps from any other user ID.

---

## 2. Create the Google Cloud Always Free VM

In the **Google Cloud Console** -> **Compute Engine** -> **VM instances** -> **Create Instance**:

- **Name:** `ytdlp-bot`
- **Region:** Choose an Always Free eligible US region: `us-west1` (Oregon), `us-central1` (Iowa), or `us-east1` (South Carolina)
- **Machine configuration:** **E2** -> **e2-micro** (2 shared vCPU, 1 GB memory)
- **Boot disk:**
  - **OS:** Ubuntu **24.04 LTS** (x86/64)
  - **Boot disk type:** **Standard persistent disk** (`pd-standard`) — *required for Always Free tier (up to 30 GB/month)*
  - **Size:** `20` GB
- **Firewall:** No inbound HTTP/HTTPS ports are needed because the bot uses outbound Telegram long polling.

> [!TIP]
> Staying in `us-west1`, `us-central1`, or `us-east1` with `e2-micro` and a `20 GB` Standard persistent disk keeps the VM within Google Cloud's Always Free usage limits (plus your $10/month Google AI Pro cloud credit covers any extra egress if needed).

---

## 3. Copy the Project to the VM

You can transfer the files using any of these options:

### Option A: `gcloud compute scp` (from your local machine)
```bash
gcloud compute scp --recurse . ytdlp-bot:~/ytdlp-bot --zone=us-central1-a
```

### Option B: Antigravity Remote SSH
1. Open the VM in Antigravity IDE using **Remote SSH**.
2. Clone or upload this repository into `~/ytdlp-bot`.

### Option C: Git repository
```bash
git clone <your-repo-url> ~/ytdlp-bot
```

---

## 4. Provision & Start the Bot on the VM

SSH into your VM and run the automated setup script:

```bash
cd ~/ytdlp-bot
bash deploy/setup-vm.sh
```

What `deploy/setup-vm.sh` does automatically:
1. Creates and persists a **2 GB `/swapfile`** so `FFmpeg` does not hit OOM kills when muxing 1080p video on 1 GB RAM.
2. Installs `ffmpeg`, `nodejs`, `python3-venv`, `python3-pip`, and `curl`.
3. Creates `venv/` and installs `requirements.txt`.
4. Installs `/etc/systemd/system/ytdlp-bot.service`.
5. Installs a daily cron job (`/etc/cron.d/ytdlp-bot-update`) at `04:00` to run `pip install -U yt-dlp` and restart `ytdlp-bot.service`.

Now configure your credentials and start the service:

```bash
nano ~/ytdlp-bot/.env
```

Set your real values:
```dotenv
BOT_TOKEN=123456789:your-real-bot-token
ALLOWED_USER_ID=123456789
DOWNLOAD_DIR=downloads
COOKIES_FILE=cookies.txt
MAX_UPLOAD_MB=49.5
```

Enable and start the service:
```bash
sudo systemctl enable --now ytdlp-bot
sudo systemctl status ytdlp-bot --no-pager
```

---

## 5. Optional: Adding `cookies.txt` for YouTube Datacenter IPs

YouTube occasionally challenges Google Cloud datacenter IPs with `"Sign in to confirm you're not a bot"`. If that happens:

1. Export YouTube cookies in **Netscape format** from a logged-in browser (prefer a throwaway/secondary Google account).
2. Upload it to `~/ytdlp-bot/cookies.txt` on the VM (`chmod 600 ~/ytdlp-bot/cookies.txt`).
3. `downloader.py` automatically passes `--cookies cookies.txt` whenever that file exists and is non-empty.

---

## 6. Monitoring & Maintenance

```bash
# Live logs
journalctl -u ytdlp-bot -f

# Restart after editing .env or pulling code
sudo systemctl restart ytdlp-bot

# Manual yt-dlp upgrade
~/ytdlp-bot/venv/bin/pip install -U yt-dlp && sudo systemctl restart ytdlp-bot
```
