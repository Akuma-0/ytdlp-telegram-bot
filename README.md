# Personal Telegram Media Downloader Bot

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![aiogram 3](https://img.shields.io/badge/aiogram-3.15%2B-26A5E4?logo=telegram&logoColor=white)
![yt-dlp](https://img.shields.io/badge/yt--dlp-curl--cffi-FF0000)
![Telethon](https://img.shields.io/badge/Telethon-MTProto%202%20GB-blue)

A lightweight, single-user Telegram bot for inspecting and downloading videos or MP3 audio from YouTube, TikTok, Instagram, X/Twitter, and [other `yt-dlp`-supported sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md). Built with `aiogram 3`, `yt-dlp`, `FFmpeg`, and optional `Telethon` MTProto support for large uploads up to ~2 GB, with automated deployment scripts for low-memory Always Free cloud VMs.

---

## Features

- **Multi-Platform Support**: Inspects and downloads media from any URL supported by `yt-dlp`.
- **Interactive Quality & Format Selection**: Displays title, duration, and a 2-column inline keyboard with estimated file sizes in MB before downloading:
  - Video presets: `1080p`, `720p`, `480p`, `360p` (or `Best` fallback if standard height presets are unavailable), merged to MP4.
  - Audio extraction: `Audio MP3` (`192K` CBR estimate/conversion).
  - Over-limit options are flagged (`⚠️ ... (>50MB)` or `(>2GB)`) and blocked before download.
- **Hybrid Upload Engine (50 MB to ~2 GB)**:
  - Files up to `49.5 MB` upload directly via the standard Telegram Bot API (`aiogram`).
  - Files above `49.5 MB` (up to `1950 MB` by default when MTProto is enabled) automatically upload via `Telethon` MTProto with `ffprobe` resolution/duration metadata, `ffmpeg`-extracted 320px JPEG video thumbnails, streaming playback support, and live progress updates.
- **Strict Single-User Access Control**: Dispatcher-level filters (`F.from_user.id == ALLOWED_USER_ID`) silently ignore all messages and callback queries from unauthorized users.
- **Anti-Bot & Datacenter IP Resilience**:
  - Automatically retries failed metadata inspection or downloads with Chrome TLS impersonation (`--impersonate chrome` via `curl-cffi`) on HTTP `403`, `410`, `429`, or Cloudflare errors.
  - Automatically passes Netscape-format `cookies.txt` and optional `YTDLP_PROXY` when configured.
- **Resource & Disk Safety**:
  - Serializes downloads and FFmpeg muxing (`asyncio.Semaphore(1)`) to prevent out-of-memory kills on 1 GB RAM VMs.
  - Verifies sufficient free disk space (`max(500 MB, estimated_mb * 2.2 + 300 MB)`) before starting a download.
  - Cleans up temporary files and thumbnails immediately after each job and expires idle selection menus after 30 minutes.
  - Supports cancelling an in-progress download or upload anytime via the inline **❌ Cancel** button or `/cancel`, immediately terminating `yt-dlp`/`ffmpeg` and deleting partial or downloaded files from disk.
- **24/7 Cloud Deployment Ready**: Includes [`deploy/setup-vm.sh`](deploy/setup-vm.sh) for Ubuntu 24.04 with a 2 GB swapfile, `systemd` service, and daily `yt-dlp` auto-update cron job.

---

## How It Works

1. Send `/start`, `/help`, or paste any HTTP(S) media URL into the chat.
2. The bot runs `yt-dlp --dump-single-json --no-playlist` and replies with an inline keyboard listing available quality presets and estimated sizes.
3. Tap a preset (or **❌ Cancel**). If the size fits within the configured limit, the bot checks free disk space, downloads/muxes the media, uploads it via Bot API or MTProto, deletes the status message, and removes all temporary files from disk.
4. While a download or upload is running, the **❌ Cancel** button stays attached to the status message (including MTProto progress updates). Tapping **❌ Cancel** or sending `/cancel` immediately terminates `yt-dlp`/`ffmpeg`, deletes any partial, downloaded, or thumbnail files from disk, and cleans up the job (active jobs are also cleaned up on graceful bot shutdown).

### Bot Commands

| Input / Command | Description |
| :--- | :--- |
| `<media URL>` | Inspect available formats, estimate sizes in MB, and show the quality selection keyboard. |
| `/start`, `/help` | Show usage instructions and cancellation tips. |
| `/cancel` | Cancel any active download or upload and delete temporary files from disk. |

---

## Prerequisites

- **Python 3.10+** (for modern typing syntax and `aiogram >= 3.15.0`)
- **`ffmpeg` and `ffprobe`** installed and available on `PATH` (required for muxing MP4 streams, MP3 extraction, and MTProto thumbnails/metadata)
- **`nodejs`** (recommended for `yt-dlp` JavaScript extractors)
- A Telegram **Bot Token** from [@BotFather](https://t.me/BotFather)
- Your numeric **Telegram User ID** (e.g., from [@userinfobot](https://t.me/userinfobot))

---

## Quick Start (Local Setup)

1. **Clone the repository:**
   ```bash
   git clone https://github.com/Akuma-0/ytdlp-telegram-bot.git
   cd ytdlp-telegram-bot
   ```

2. **Create and activate a virtual environment:**

   Linux / macOS:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```

   Windows (PowerShell):
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and set at least `BOT_TOKEN` and `ALLOWED_USER_ID`.

5. **Run the bot:**
   ```bash
   python bot.py
   ```

---

## Configuration (`.env` Reference)

Configuration is loaded from `.env` via `python-dotenv` (see [`.env.example`](.env.example) and [`config.py`](config.py)).

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `BOT_TOKEN` | Yes | — | Telegram bot token from `@BotFather`. |
| `ALLOWED_USER_ID` | Yes | — | Positive integer Telegram user ID authorized to use the bot. |
| `DOWNLOAD_DIR` | No | `downloads` | Directory for temporary downloaded media and thumbnails (relative paths resolve from project root). |
| `COOKIES_FILE` | No | `cookies.txt` | Path to a Netscape-format cookies file passed to `yt-dlp --cookies` when present and non-empty. |
| `YTDLP_PROXY` | No | — | Optional HTTP or SOCKS5 proxy URL passed to `yt-dlp --proxy` (helpful if datacenter IPs are blocked). |
| `TG_API_ID` | No | — | Telegram API ID from [my.telegram.org](https://my.telegram.org) to enable MTProto large uploads. |
| `TG_API_HASH` | No | — | Telegram API Hash from [my.telegram.org](https://my.telegram.org) to enable MTProto large uploads. |
| `MAX_UPLOAD_MB` | No | `49.5` (or `1950` with MTProto) | Maximum allowed file size in MB. |

> [!IMPORTANT]
> [`.env.example`](.env.example) sets `MAX_UPLOAD_MB=49.5` explicitly. When you add `TG_API_ID` and `TG_API_HASH` to enable >50 MB uploads, **clear `MAX_UPLOAD_MB=` (leave it blank)** so the bot auto-selects `1950.0` MB (~2 GB), or set an explicit value up to `1950`.

---

## Enabling Large Uploads (>50 MB, up to ~2 GB)

Telegram's standard Bot API restricts bot uploads to 50 MB. To upload larger videos:

1. Sign in at [https://my.telegram.org](https://my.telegram.org) and create an application under **API development tools** to obtain `api_id` and `api_hash`.
2. Add them to `.env` and leave `MAX_UPLOAD_MB` blank:
   ```dotenv
   TG_API_ID=12345678
   TG_API_HASH=your_api_hash_here
   MAX_UPLOAD_MB=
   ```
3. Restart the bot. Files larger than `49.5 MB` will now upload through Telethon MTProto (`telethon_bot.session` is created automatically in the project root and is ignored by `.gitignore`).

---

## Using `cookies.txt` (Optional)

Some sites (especially YouTube from cloud datacenter IPs) may prompt `"Sign in to confirm you're not a bot"`. To work around this:

1. Export cookies in **Netscape format** from a logged-in browser session (use a secondary/throwaway account).
2. Save the file as `cookies.txt` in the project root (or the path set in `COOKIES_FILE`) and restrict permissions on Linux (`chmod 600 cookies.txt`).
3. [`downloader.py`](downloader.py) automatically includes `--cookies` whenever the file exists and is non-empty.

---

## Cloud Deployment (24/7 Always Free)

The [`deploy/setup-vm.sh`](deploy/setup-vm.sh) script automates provisioning on **Ubuntu 24.04**:
- Creates a persistent 2 GB `/swapfile` (`vm.swappiness=10`) so `FFmpeg` does not OOM on 1 GB RAM VMs.
- Installs `ffmpeg`, `nodejs`, `python3-venv`, `python3-pip`, and `curl`.
- Sets up `venv/` and installs [`requirements.txt`](requirements.txt).
- Installs the [`ytdlp-bot.service`](deploy/ytdlp-bot.service) `systemd` unit.
- Adds a daily `04:00` cron job (`/etc/cron.d/ytdlp-bot-update`) to update `yt-dlp[default,curl-cffi]` and restart the service.

Step-by-step guides are included for both major Always Free tiers:
- [Google Cloud Always Free (`e2-micro`) Deployment Guide](deploy/README-GCP.md)
- [Oracle Cloud Always Free (Ampere / AMD Micro) Deployment Guide](deploy/README-OCI.md)

### Packaging a Deployment Archive (`.tar.gz`)

Every push to `main` (or `v*` tag) automatically runs tests via [`.github/workflows/release-archive.yml`](.github/workflows/release-archive.yml), builds `ytdlp-bot-deploy.tar.gz`, and publishes it to **GitHub Releases** (and as a workflow artifact).

To download and extract the latest auto-built archive directly on your VM:

```bash
mkdir -p ~/ytdlp-bot && curl -fsSL https://github.com/Akuma-0/ytdlp-telegram-bot/releases/latest/download/ytdlp-bot-deploy.tar.gz | tar -xzf - -C ~/ytdlp-bot
```

Or, to build the archive locally from the project root (works on Linux, macOS, and Windows PowerShell):

```bash
tar --exclude=.git --exclude=.github --exclude=venv --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache --exclude=.env --exclude=cookies.txt --exclude="*.session*" --exclude="*.gz" --exclude="downloads/*" -czf ytdlp-bot-deploy.tar.gz .
```

After copying a local archive to the VM (e.g., via `scp`), extract it:

```bash
mkdir -p ~/ytdlp-bot && tar -xzf ytdlp-bot-deploy.tar.gz -C ~/ytdlp-bot
```

> `*.gz` is listed in [`.gitignore`](.gitignore) so generated deployment archives are not tracked by Git.

---

## Project Structure

```text
.
├── .github/
│   └── workflows/
│       └── release-archive.yml  # CI tests, .tar.gz packaging & GitHub Release publishing
├── bot.py                  # Application entrypoint, single-user filters, polling & shutdown cleanup
├── config.py               # Environment loading, path resolution, limits & timeouts
├── handlers.py             # /start, /help, /cancel, URL inspection, keyboards & upload flow
├── downloader.py           # Async yt-dlp wrapper, process-tree kill, disk checks & cleanup
├── uploader.py             # Telethon MTProto uploader, ffprobe metadata & thumbnail extraction
├── requirements.txt        # Python dependencies
├── .env.example            # Environment variable template
├── deploy/
│   ├── setup-vm.sh         # Ubuntu 24.04 automated setup script
│   ├── ytdlp-bot.service   # systemd service template
│   ├── README-GCP.md       # Google Cloud e2-micro guide
│   └── README-OCI.md       # Oracle Cloud Always Free guide
└── tests/
    ├── test_downloader.py  # Unit tests for format parsing, impersonation, cancellation & cleanup
    ├── test_handlers.py    # Unit tests for URL extraction, keyboards, TTL, callbacks & /cancel
    └── test_uploader.py    # Unit tests for MTProto entity resolution, progress, subprocess kill & disk checks
```

---

## Running Tests

The test suite uses Python's built-in `unittest` module (no external test runner required):

```bash
python -m unittest discover -s tests -v
```

---

## Disclaimer

This project is intended for personal use only. Please respect the terms of service of the websites you download from and applicable copyright laws.
