import os
import unittest
from unittest import mock

from config import secrets


class TelegramOptionalTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in
                       ("ENABLE_TELEGRAM_BOT", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ADMIN_IDS",
                        "ENABLE_INSTAGRAM_WATCHER", "INSTAGRAM_USERNAME", "INSTAGRAM_PASSWORD")}
        for k in self._saved:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_telegram_off_by_default_and_token_not_required(self):
        self.assertFalse(secrets.telegram_bot_enabled())
        with mock.patch.object(secrets, "TELEGRAM_BOT_TOKEN", ""):
            self.assertTrue(secrets.validate_secrets())

    def test_telegram_enabled_requires_token(self):
        for value in ("1", "true", "yes"):
            os.environ["ENABLE_TELEGRAM_BOT"] = value
            self.assertTrue(secrets.telegram_bot_enabled())
            with mock.patch.object(secrets, "TELEGRAM_BOT_TOKEN", ""):
                self.assertFalse(secrets.validate_secrets())
            os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
            self.assertTrue(secrets.validate_secrets())
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)

    def test_instagram_credentials_not_required_and_watcher_off_without_cookies(self):
        # No IG username/password, no Telegram: validation still passes.
        with mock.patch.object(secrets, "TELEGRAM_BOT_TOKEN", ""):
            self.assertTrue(secrets.validate_secrets())
        self.assertFalse(secrets.instagram_watcher_enabled(cookies_paths=[]))
        os.environ["ENABLE_INSTAGRAM_WATCHER"] = "1"
        self.assertTrue(secrets.instagram_watcher_enabled(cookies_paths=[]))
        os.environ["ENABLE_INSTAGRAM_WATCHER"] = "0"
        self.assertFalse(secrets.instagram_watcher_enabled(cookies_paths=[]))

    def test_watchdog_alert_is_noop_when_telegram_off_or_unconfigured(self):
        from services import watchdog
        with mock.patch.object(watchdog.requests, "post") as post:
            watchdog.send_telegram_alert("hello")  # off by default
            os.environ["ENABLE_TELEGRAM_BOT"] = "1"
            with mock.patch.object(secrets, "TELEGRAM_BOT_TOKEN", ""):
                watchdog.send_telegram_alert("hello")  # enabled, no token/admins
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
