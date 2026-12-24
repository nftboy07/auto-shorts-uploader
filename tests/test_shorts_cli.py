import unittest
from unittest.mock import patch

import shorts


class TestShortsCLI(unittest.TestCase):
    def test_parse_target_username(self):
        self.assertEqual(shorts.parse_target("cristiano"), ("username", "cristiano"))
        self.assertEqual(shorts.parse_target("@cristiano"), ("username", "cristiano"))
        self.assertEqual(
            shorts.parse_target("https://www.instagram.com/cristiano/"),
            ("username", "cristiano"),
        )

    def test_parse_target_reel_url(self):
        self.assertEqual(
            shorts.parse_target("https://www.instagram.com/reel/C8xYz123Abc/"),
            ("url", "C8xYz123Abc"),
        )
        self.assertEqual(
            shorts.parse_target("https://instagram.com/reels/C8xYz123Abc/?igsh=123"),
            ("url", "C8xYz123Abc"),
        )
        self.assertEqual(
            shorts.parse_target("https://www.instagram.com/p/C8xYz123Abc/"),
            ("url", "C8xYz123Abc"),
        )

    def test_main_requires_youtube_auth_when_uploading(self):
        with patch("shorts.get_youtube_service", return_value=None):
            code = shorts.main(["@someuser"])
        self.assertEqual(code, 1)

    def test_main_dry_run_skips_youtube_auth_and_upload(self):
        fake_item = {
            "video_id": "ABC123",
            "local_path": "/tmp/ABC123.mp4",
            "creator": "someuser",
            "caption": "Cool reel!",
            "duration": 15.0,
        }
        with (
            patch("shorts.get_youtube_service") as mock_yt,
            patch("shorts._find_cookies_path", return_value=None),
            patch(
                "shorts.fetch_reels_for_username",
                return_value=[("ABC123", "https://www.instagram.com/reel/ABC123/")],
            ),
            patch("shorts.download_and_prepare", return_value=fake_item),
            patch("shorts.upload_short") as mock_upload,
        ):
            code = shorts.main(["@someuser", "--limit", "1", "--dry-run", "--no-ai"])

        self.assertEqual(code, 0)
        mock_yt.assert_not_called()
        mock_upload.assert_not_called()

    def test_main_upload_flow_passes_privacy_and_no_ai(self):
        fake_item = {
            "video_id": "ABC123",
            "local_path": "/tmp/ABC123.mp4",
            "creator": "someuser",
            "caption": "Cool reel!",
            "duration": 15.0,
        }
        with (
            patch("shorts.get_youtube_service", return_value=object()),
            patch("shorts._find_cookies_path", return_value=None),
            patch(
                "shorts.fetch_reels_for_username",
                return_value=[("ABC123", "https://www.instagram.com/reel/ABC123/")],
            ),
            patch("shorts.download_and_prepare", return_value=fake_item),
            patch("shorts.upload_short", return_value="YT_ID_999") as mock_upload,
        ):
            code = shorts.main(
                ["someuser", "--limit", "1", "--privacy", "unlisted", "--no-ai"]
            )

        self.assertEqual(code, 0)
        mock_upload.assert_called_once_with(
            video_id="ABC123",
            local_path="/tmp/ABC123.mp4",
            creator="someuser",
            original_caption="Cool reel!",
            privacy_status="unlisted",
            use_ai=False,
        )

    def test_main_all_flag_passes_none_limit(self):
        with (
            patch("shorts._find_cookies_path", return_value=None),
            patch(
                "shorts.fetch_reels_for_username",
                return_value=[("ABC123", "https://www.instagram.com/reel/ABC123/")],
            ) as mock_fetch,
            patch("shorts.download_and_prepare", return_value=None),
        ):
            code = shorts.main(["@someuser", "--all", "--download-only"])

        self.assertEqual(code, 0)
        mock_fetch.assert_called_once_with(
            username="someuser",
            limit=None,
            cookies_path=None,
            proxy=None,
        )


if __name__ == "__main__":
    unittest.main()
