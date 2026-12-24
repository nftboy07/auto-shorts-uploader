import os
from pathlib import Path

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

def load_env(env_path: Path = BASE_DIR / ".env"):
    """Simple parser to load environment variables from a .env file."""
    if not env_path.exists():
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

# Load environment variables from .env if present
load_env()

# API Keys and Secrets
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
INSTAGRAM_USERNAME = os.getenv("INSTAGRAM_USERNAME", "")
INSTAGRAM_PASSWORD = os.getenv("INSTAGRAM_PASSWORD", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# YouTube credentials
YOUTUBE_CLIENT_SECRETS_FILE = os.getenv(
    "YOUTUBE_CLIENT_SECRETS_FILE", 
    str(BASE_DIR / "config" / "client_secrets.json")
)
YOUTUBE_CREDENTIALS_FILE = os.getenv(
    "YOUTUBE_CREDENTIALS_FILE", 
    str(BASE_DIR / "config" / "youtube_credentials.json")
)

def telegram_bot_enabled() -> bool:
    """Telegram is optional and off by default (Muse/chat is the control
    plane). Only start the bot when explicitly enabled."""
    return os.getenv("ENABLE_TELEGRAM_BOT", "").strip().lower() in ("1", "true", "yes")

def instagram_watcher_enabled(cookies_paths=None) -> bool:
    """Legacy yt-dlp/instaloader watcher is optional.

    The default source feed is Muse's connected Instagram account, so no
    Instagram username/password/cookies are required. The watcher only runs
    when explicitly enabled (ENABLE_INSTAGRAM_WATCHER=1/true/yes) or when a
    valid cookies file is already present (preserving legacy VPS behavior).
    ENABLE_INSTAGRAM_WATCHER=0/false/no forces it off.
    """
    flag = os.getenv("ENABLE_INSTAGRAM_WATCHER", "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    if cookies_paths is None:
        cookies_paths = [BASE_DIR / "config" / "instagram_cookies.txt",
                         BASE_DIR / "instagram_cookies.txt"]
    for path in cookies_paths:
        try:
            content = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "instagram.com" in content and "sessionid" in content:
            return True
    return False

def validate_secrets() -> bool:
    """Validate that required secrets are present.

    Instagram credentials/cookies are never required (source is fed via
    Muse's connected Instagram account; the legacy watcher is optional).
    Telegram token is required only when the Telegram bot is enabled.
    """
    required = {}
    if telegram_bot_enabled():
        required["TELEGRAM_BOT_TOKEN"] = os.getenv("TELEGRAM_BOT_TOKEN", "") or TELEGRAM_BOT_TOKEN
    missing = [k for k, v in required.items() if not v]
    if missing:
        print(f"Warning: Missing required secrets: {', '.join(missing)}")
        return False
    return True
