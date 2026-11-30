# Deploying to Oracle Cloud Always Free (Ubuntu 24.04)

Oracle Cloud Infrastructure (OCI) offers a generous **Always Free** tier with no \$30 prepayment requirement, and the existing [setup-vm.sh](setup-vm.sh) script works out of the box on an OCI Ubuntu 24.04 VM.

---

## 1. Create Your Oracle Cloud Account (Important Tips)

Oracle's fraud check during sign-up is strict—follow these tips so your account is approved on the first try:
- **Use your real information:** Your name, billing address, phone number, and country **must match your bank card** exactly.
- **Turn off any VPN / proxy** during sign-up.
- **Card verification:** Oracle places a temporary **~\$1 USD** authorization hold (automatically reversed) to verify the card. Debit/credit cards generally work, though some virtual/prepaid cards are rejected.
- **Home Region:** Pick a region close to you (or `Frankfurt`, `London`, `Ashburn`, `Phoenix`, etc.). You cannot change your Home Region later, and Always Free resources live in your Home Region.

---

## 2. Create Your Telegram Bot & Get Your User ID

1. In Telegram, message **[@BotFather](https://t.me/BotFather)** → `/newbot` → copy your **Bot Token**.
2. In Telegram, message **[@userinfobot](https://t.me/userinfobot)** → copy your numeric **User ID** (`Id`).

---

## 3. Create the Always Free Ubuntu 24.04 VM

In the **Oracle Cloud Console** → **Compute** → **Instances** → **Create Instance**:

1. **Name:** `ytdlp-bot`
2. **Image and shape:**
   - **Image:** Click **Change Image** → **Canonical Ubuntu** → **24.04** (choose `24.04` or `24.04 Minimal`; **aarch64** if using Ampere, or **x86_64** if using AMD Micro).
   - **Shape:** Click **Change Shape** → **Ampere** → **`VM.Standard.A1.Flex`** (Always Free-eligible):
     - Set **1–2 OCPUs** and **6–12 GB RAM** (Always Free allows up to 4 OCPUs and 24 GB RAM total across A1 instances).
     - *If Ampere shows "Out of host capacity":* switch to **AMD** → **`VM.Standard.E2.1.Micro`** (1 OCPU, 1 GB RAM, Always Free-eligible; `setup-vm.sh` automatically creates a 2 GB `/swapfile` so `FFmpeg` won't run out of memory).
3. **Primary VNIC / Networking:**
   - Select **Assign a public IPv4 address**.
   - No extra inbound firewall ports are needed (the bot uses outbound Telegram polling).
4. **Add SSH keys:**
   - Choose **Generate a key pair for me** and click **Save Private Key** (e.g., `%USERPROFILE%\.ssh\oci-ytdlp.key`) and **Save Public Key**.
5. **Boot volume:** Leave the default (~47 GB, Always Free allows up to 200 GB total block/boot volume storage).
6. Click **Create**, and wait ~1–2 minutes until the instance state is **Running** and a **Public IPv4 address** appears.

---

## 4. Fix Windows Key Permissions & Copy the Project

Open **PowerShell** on Windows (replace `<VM_PUBLIC_IP>` and the key path with yours):

```powershell
# Restrict key permissions so Windows OpenSSH accepts it
$key = "$env:USERPROFILE\.ssh\oci-ytdlp.key"
icacls $key /inheritance:r
icacls $key /grant:r "$($env:USERNAME):(R)"

# Test SSH login (default OCI Ubuntu username is "ubuntu")
ssh -i $key ubuntu@<VM_PUBLIC_IP> "uname -a"
```

Create `~/ytdlp-bot` on the VM and upload the project (excluding `venv/`, `.env`, `__pycache__/`, `.git/`):

```powershell
cd path\to\vid-downloader
tar --exclude=venv --exclude=.env --exclude=__pycache__ --exclude=.git -cf - . | ssh -i $key ubuntu@<VM_PUBLIC_IP> "mkdir -p ~/ytdlp-bot && tar -xf - -C ~/ytdlp-bot"
```

*(Alternatively, you can connect via **Antigravity Remote SSH** or `git clone` into `~/ytdlp-bot`.)*

---

## 5. Provision & Start the Bot on the VM

SSH into the VM and run the setup script:

```bash
ssh -i "$env:USERPROFILE\.ssh\oci-ytdlp.key" ubuntu@<VM_PUBLIC_IP>
cd ~/ytdlp-bot
bash deploy/setup-vm.sh
```

`deploy/setup-vm.sh` automatically:
1. Adds a persistent 2 GB `/swapfile` (if not already present).
2. Installs `ffmpeg`, `nodejs`, `python3-venv`, `python3-pip`, and `curl`.
3. Creates `venv/` and installs `requirements.txt`.
4. Configures `/etc/systemd/system/ytdlp-bot.service` and a daily `04:00` `yt-dlp` auto-update cron job (`/etc/cron.d/ytdlp-bot-update`).

Next, add your Telegram credentials and start the service:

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

Start the bot and verify it is running:
```bash
sudo systemctl enable --now ytdlp-bot
sudo systemctl status ytdlp-bot --no-pager
journalctl -u ytdlp-bot -f
```

---

## 6. Always Free Tips & Troubleshooting

- **Idle VM Reclamation (Free Tier only):** Oracle may reclaim Always Free instances on *Free Tier* accounts if CPU, memory, and network utilization stay below Oracle's idle thresholds for 7 consecutive days. Using the bot periodically helps, or upgrading your account to **Pay As You Go (PAYG)** removes idle reclamation (and lets you launch Ampere A1 shapes much more easily) while **still charging \$0** as long as you stay inside Always Free limits (<= 4 A1 OCPUs, <= 24 GB RAM, <= 200 GB storage, <= 10 TB/month outbound data).
- **YouTube `"Sign in to confirm you're not a bot"`:** Export Netscape-format cookies from a throwaway browser session and upload them to `~/ytdlp-bot/cookies.txt` (`chmod 600 ~/ytdlp-bot/cookies.txt`). `downloader.py` picks it up automatically.
