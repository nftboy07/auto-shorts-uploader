import asyncio
import sys
from pathlib import Path

# Add project root to path for imports
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from utils import app_logger, error_logger
from config import load_settings
from config.secrets import telegram_bot_enabled, validate_secrets
from database import add_account, log_action
from services import start_watchdog
from scheduler import start_scheduler

async def main():
    """Main execution thread for the bot."""
    app_logger.info("Starting Automated Instagram -> YouTube Shorts Agent...")
    
    # 1. Start Watchdog (hooks uncaught exceptions)
    start_watchdog()
    
    # 2. Validate environment secrets
    if not validate_secrets():
        app_logger.warning("Bot is starting, but some required credentials are missing. Check your .env file.")
        
    # 3. Seed configured source accounts into the DB (idempotent upsert),
    # so a fresh deploy watches them without a manual /add_account.
    settings = load_settings()
    for username in (settings.get("instagram", {}) or {}).get("accounts", []) or []:
        if add_account(str(username)):
            app_logger.info(f"Seeded monitored Instagram account: @{username}")

    # 4. Start APScheduler (IG watching & scheduled uploads)
    start_scheduler()
    
    # 5. Telegram is optional and off by default: Muse/chat is the control
    # plane, and the scheduler (IG scan + hourly upload) runs on its own.
    # Lazy import so scheduler-only mode needs neither the
    # python-telegram-bot package nor a bot token.
    if telegram_bot_enabled():
        from telegram_bot import run_bot_async
        await run_bot_async()
    else:
        app_logger.info("Telegram bot disabled (ENABLE_TELEGRAM_BOT not set); running scheduler-only.")
    
    log_action("startup", "Bot process started successfully.")
    
    # 6. Keep the event loop running
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        app_logger.info("Bot execution stopped by user request.")
    except Exception as e:
        error_logger.critical(f"Bot crashed on startup: {e}", exc_info=True)
        sys.exit(1)
