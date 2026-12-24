# Automated Instagram → YouTube Shorts Agent

An autonomous Python system designed to run 24/7, monitor Instagram accounts (source: @aflah_muh_md), download vertical reels, filter them (based on length, aspect ratio, resolution, and hashes), generate optimized YouTube metadata using the Gemini API, and upload them to YouTube Shorts (destination: the jackcrypto85 account, channel Viralclips).

**Default run mode is scheduler-only**: Instagram scanning plus the hourly upload job, with Muse/chat as the control plane. Telegram is optional and **off by default** — set `ENABLE_TELEGRAM_BOT=1` (plus a bot token and provisioned admin IDs) only if you want the Telegram Bot Command Center back.

---

## Quick Start (Simple 1-Command CLI)

If you just want to download Reels from an Instagram username (or a single Reel URL) and upload them to YouTube Shorts in one command, use `shorts.py`:

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Authorize your YouTube channel once (requires config/client_secrets.json)
python3 auth_youtube.py

# 3. Download recent Reels from a username and upload as YouTube Shorts
python3 shorts.py @username --limit 5
```

Useful options:
- `python3 shorts.py @username --all` — download **all** available Reels from the account (or `--limit 0`)
- `python3 shorts.py @username --dry-run` — download & preview generated titles/tags without uploading
- `python3 shorts.py @username --download-only` — only download (and trim to ≤60s) into `downloads/`
- `python3 shorts.py @username --privacy unlisted` — upload as `public`, `unlisted`, or `private`
- `python3 shorts.py https://www.instagram.com/reel/CODE/` — download & upload a single Reel URL

> **Note on Instagram access:** Public profiles work anonymously via `instaloader` when Instagram allows it. If Instagram blocks unauthenticated requests, export your Instagram cookies to `config/instagram_cookies.txt` (or pass `--cookies path/to/cookies.txt`).

---

## Folder Structure

```
project/
├── main.py                     # Entry point
├── Dockerfile                  # Container definition
├── docker-compose.yml          # Multi-container config
├── requirements.txt            # Python dependencies
├── shortsbot.service           # systemd unit file
├── config/
│   ├── settings.yaml           # App configuration settings
│   ├── secrets.py              # Secret manager
│   ├── client_secrets.json     # YouTube OAuth secrets (User supplied)
│   └── youtube_credentials.json# Refreshed YouTube OAuth tokens (Auto generated)
├── telegram_bot/
│   ├── controller.py           # Telegram bot initiator
│   └── commands.py             # Command handlers
├── instagram/
│   ├── watcher.py              # Account monitor
│   └── downloader.py           # Reel downloader
├── youtube/
│   ├── uploader.py             # Resumable YouTube uploader
│   └── metadata_generator.py   # Gemini metadata AI generator
├── scheduler/
│   └── jobs.py                 # Cron schedules and randomized queue planning
├── database/
│   ├── db.py                   # SQLite schema initialization
│   └── models.py               # Data layer queries
├── services/
│   ├── health.py               # Diagnostic runner
│   └── watchdog.py             # Process memory leak checker & error recovery
└── utils/
    ├── helpers.py              # ffprobe video inspector & file hashing
    └── logger.py               # App, error, and upload logging handlers
```

---

## Setup & Installation

### 1. Prerequisite API Credentials

Create a `.env` file in the root folder with the following properties:

```env
# Instagram source is fed via Muse's connected Instagram account (@aflah_muh_md);
# no Instagram login/cookies are required. Legacy watcher credentials are optional:
# INSTAGRAM_USERNAME=your_instagram_username
# INSTAGRAM_PASSWORD=your_instagram_password
GEMINI_API_KEY=your_gemini_api_key
# Optional, only if you want the Telegram bot (off by default):
# ENABLE_TELEGRAM_BOT=1
# TELEGRAM_BOT_TOKEN=your_telegram_bot_token
# TELEGRAM_ADMIN_IDS=123456789
# Optional legacy yt-dlp/instaloader watcher (off unless cookies present):
# ENABLE_INSTAGRAM_WATCHER=1
```

### 2. YouTube OAuth Secrets

1. Go to the [Google Cloud Console](https://console.cloud.google.com/).
2. Create a project and enable the **YouTube Data API v3**.
3. Create an **OAuth 2.0 Client ID** (Desktop Application type).
4. Download the client secrets JSON, rename it to `client_secrets.json`, and place it in the `config/` directory.

### 3. Deploy on VPS via Docker (Recommended)

To run the containerized agent on your VPS:

```bash
# Build and run in background
docker-compose up --build -d

# Check runtime logs
docker-compose logs -f
```

### 4. Deploy via systemd (Native Ubuntu VPS)

To run the agent directly as a Linux systemd service:

```bash
# Clone the repository to /opt
sudo mv instagram-youtube-shorts-agent /opt/instagram-youtube-shorts-agent
cd /opt/instagram-youtube-shorts-agent

# Set up virtual environment and install requirements
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Register systemd unit
sudo cp shortsbot.service /etc/systemd/system/shortsbot.service
sudo systemctl daemon-reload
sudo systemctl enable shortsbot.service
sudo systemctl start shortsbot.service

# View log outputs
journalctl -u shortsbot.service -f
```

### 5. Automated Deployment (CI/CD via GitHub Actions)

To automatically deploy code modifications to your VPS upon pushing to the `main` branch:
1. Go to your GitHub repository **Settings** > **Secrets and variables** > **Actions**.
2. Define the following Repository Secrets:
   - `VPS_SSH_HOST`: The IP address of your VPS.
   - `VPS_SSH_USER`: The SSH user (e.g. `root` or `ubuntu`).
   - `VPS_SSH_KEY`: The private SSH Key used to log into the VPS (e.g. the content of `id_rsa` or similar).
   - `VPS_SSH_PORT`: The SSH port (defaults to `22` if not specified).
   - `TELEGRAM_ADMIN_IDS`: Comma-separated numeric Telegram user IDs allowed to control the bot (written to `.env` on deploy). Without this (or `telegram.allowed_admins` in `config/settings.yaml`) the bot rejects everyone.
   - `XRAY_CONFIG_JSON`: Full contents of `config/xray_config.json` (proxy credentials — never commit this file; see `config/xray_config.example.json`). If unset, deploy restores the xray config already on the VPS.
3. The repository contains a workflow file at `.github/workflows/deploy.yml` which triggers on push and automates the pull-rebuild-restart cycle on the host VPS.

---

## Telegram Bot Command Reference (optional, off by default)

The Telegram bot only starts when `ENABLE_TELEGRAM_BOT=1` (or `true`/`yes`) is set; otherwise the agent runs scheduler-only and Muse/chat is the control plane. If you do enable it, before first use provision your numeric Telegram user ID as an admin: set `telegram.allowed_admins` in `config/settings.yaml`, or set the `TELEGRAM_ADMIN_IDS` environment variable (comma-separated; on the VPS this comes from the `TELEGRAM_ADMIN_IDS` Actions secret). There is **no auto-registration**: if no admin is configured, the bot rejects every caller. Then start a conversation with your bot on Telegram and run `/start`.

### Bot Commands
- `/start`, `/help`, `/list` - Greet user & show commands
- `/status` - Bot running state and queue size
- `/health` - Diagnostics report (CPU/RAM/DB)
- `/logs` - Fetch latest 50 lines of logs
- `/lastupload` - Details of the last video uploaded to YouTube
- `/queue` - Displays list of downloaded Reels pending upload
- `/upload_now` - Forces immediate upload of the first video in the queue
- `/pause` - Suspends monitoring and uploading jobs
- `/resume` - Resumes suspended scheduler jobs
- `/accounts` - Lists monitored Instagram profiles
- `/add_account <username>` - Watch a new profile
- `/remove_account <username>` - Stop watching a profile
- `/proxies` - Lists registered proxies
- `/add_proxy <url>` - Register a proxy (e.g. `http://user:pass@ip:port`)
- `/remove_proxy <url>` - Deregister a proxy
- `/stats` - Analytics report showing views, likes, and subscribers
- `/history` - Recent action history log
- `/update` - Performs a `git pull`, updates requirements, and restarts the process

### Admin-Only Commands
- `/shell <command>` - Executes a shell terminal command on the server (VPS). Disabled by default; only runs if `ENABLE_SHELL_COMMAND=1` is set on the server
- `/system_info` - Detailed host system operating specifications
