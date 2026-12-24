import os
import tempfile
import unittest
from pathlib import Path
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
                "shorts.fetch_reel_items_for_username",
                return_value=[{
                    "shortcode": "ABC123",
                    "url": "https://www.instagram.com/reel/ABC123/",
                    "post_id": "ABC123",
                    "video_url": "https://example.invalid/v.mp4",
                    "creator": "someuser",
                    "caption": "Cool reel!",
                    "source": "instagram-cli",
                }],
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
                "shorts.fetch_reel_items_for_username",
                return_value=[{
                    "shortcode": "ABC123",
                    "url": "https://www.instagram.com/reel/ABC123/",
                    "post_id": "ABC123",
                    "video_url": "https://example.invalid/v.mp4",
                    "creator": "someuser",
                    "caption": "Cool reel!",
                    "source": "instagram-cli",
                }],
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
                "shorts.fetch_reel_items_for_username",
                return_value=[{
                    "shortcode": "ABC123",
                    "url": "https://www.instagram.com/reel/ABC123/",
                    "post_id": "ABC123",
                    "video_url": None,
                    "creator": "someuser",
                    "caption": "",
                    "source": "instaloader",
                }],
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
            attest_rights=False,
        )


class TestInstagramCliRoute(unittest.TestCase):
    def test_own_account_licensed_reel_kept_for_ytdlp_fallback(self):
        def fake_cli(args):
            if args[0] == "accounts":
                return {"accounts": [{"username": "aflah_muh_md", "user_fbid": "111"}]}
            if args[0] == "posts":
                return {"posts": [
                    {"post_id": "1", "username": "aflah_muh_md",
                     "url": "https://www.instagram.com/reel/LICENSED/",
                     "post_caption": "licensed"},  # no video_url
                    {"post_id": "2", "username": "aflah_muh_md",
                     "url": "https://www.instagram.com/reel/GOOD1/",
                     "post_caption": "hi",
                     "video_url": "https://example.invalid/2.mp4"},
                ]}
            return None

        with patch("shorts._run_instagram_cli", side_effect=fake_cli):
            items = shorts.fetch_reel_items_for_username(
                "aflah_muh_md", limit=1, cookies_path=None, cookies_resolved=True
            )
        self.assertEqual(len(items), 1)
        # Licensed reel has no video_url; kept so yt-dlp can fetch it.
        self.assertEqual(items[0]["shortcode"], "LICENSED")
        self.assertIsNone(items[0]["video_url"])
        self.assertEqual(items[0]["source"], "instagram-cli")

    def test_other_account_does_not_use_connector_route(self):
        def fake_cli(args):
            if args[0] == "accounts":
                return {"accounts": [{"username": "aflah_muh_md", "user_fbid": "111"}]}
            raise AssertionError("posts must not be called for other accounts")

        with (
            patch("shorts._run_instagram_cli", side_effect=fake_cli),
            patch("shorts._fetch_reels_instaloader", return_value=[]),
        ):
            items = shorts.fetch_reel_items_for_username(
                "someoneelse", limit=1, cookies_path=None, cookies_resolved=True
            )
        self.assertEqual(items, [])

    def test_pagination_follows_cursor_without_duplicates(self):
        pages = [
            {"posts": [{"post_id": "1", "username": "aflah_muh_md",
                        "url": "https://www.instagram.com/reel/AAA/",
                        "video_url": "https://example.invalid/1.mp4"}],
             "has_next_page": True, "next_cursor": "cursor-1"},
            {"posts": [{"post_id": "1", "username": "aflah_muh_md",
                        "url": "https://www.instagram.com/reel/AAA/",
                        "video_url": "https://example.invalid/1.mp4"},
                       {"post_id": "2", "username": "aflah_muh_md",
                        "url": "https://www.instagram.com/reel/BBB/",
                        "video_url": "https://example.invalid/2.mp4"}],
             "has_next_page": False, "next_cursor": None},
        ]
        calls = []

        def fake_cli(args):
            if args[0] == "accounts":
                return {"accounts": [{"username": "aflah_muh_md", "user_fbid": "111"}]}
            calls.append(args)
            return pages[len(calls) - 1]

        with patch("shorts._run_instagram_cli", side_effect=fake_cli):
            items = shorts.fetch_reel_items_for_username(
                "aflah_muh_md", limit=None, cookies_path=None, cookies_resolved=True
            )
        self.assertEqual([i["shortcode"] for i in items], ["AAA", "BBB"])
        self.assertIn("--after", calls[1])

    def test_attest_rights_reads_non_linked_account_by_username(self):
        seen = []

        def fake_cli(args):
            if args[0] == "accounts":
                return {"accounts": [{"username": "aflah_muh_md", "user_fbid": "111"}]}
            seen.append(args)
            return {"posts": [{"post_id": "9", "username": "myotheracct",
                               "url": "https://www.instagram.com/reel/CCC/",
                               "video_url": "https://example.invalid/9.mp4"}],
                    "has_next_page": False}

        with patch("shorts._run_instagram_cli", side_effect=fake_cli):
            items = shorts.fetch_reel_items_for_username(
                "myotheracct", limit=1, cookies_path=None,
                cookies_resolved=True, attest_rights=True,
            )
        self.assertEqual(len(items), 1)
        self.assertIn("--username", seen[0])

    def test_direct_download_dry_run_does_not_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            def fake_download(url, dest, proxy=None):
                Path(dest).write_bytes(b"fake-mp4")
                return True

            with (
                patch.object(shorts, "DOWNLOADS_DIR", Path(tmp)),
                patch("shorts._download_direct", side_effect=fake_download),
                patch("shorts.video_exists", return_value=False),
                patch("shorts.get_video_metadata",
                      return_value={"duration": 10.0, "width": 720, "height": 1280}),
                patch("shorts.calculate_file_hash", return_value="abc"),
                patch("shorts.add_video") as mock_add,
            ):
                item = shorts.download_and_prepare(
                    shortcode="GOOD1",
                    reel_url="https://www.instagram.com/reel/GOOD1/",
                    direct_url="https://example.invalid/2.mp4",
                    post_id="2",
                    creator_hint="aflah_muh_md",
                    caption_hint="hi",
                    record=False,
                )
        self.assertIsNotNone(item)
        self.assertEqual(item["video_id"], "2")
        mock_add.assert_not_called()


class TestUploaderProxy(unittest.TestCase):
    def test_authorized_http_honors_proxy_and_ca_env(self):
        from youtube import uploader

        env = {
            "https_proxy": "http://user:pass@proxy.example:3128",
            "SSL_CERT_FILE": "/tmp/ca-bundle.pem",
        }
        with (
            patch.dict(os.environ, env, clear=False),
            patch.object(uploader.httplib2, "Http") as mock_http,
            patch.object(uploader.google_auth_httplib2, "AuthorizedHttp") as mock_auth,
        ):
            uploader._authorized_http(object())
        _, kwargs = mock_http.call_args
        self.assertEqual(kwargs["ca_certs"], "/tmp/ca-bundle.pem")
        self.assertEqual(kwargs["proxy_info"].proxy_host, "proxy.example")
        self.assertEqual(kwargs["proxy_info"].proxy_port, 3128)
        mock_auth.assert_called_once()


class TestSchedulerAndYdlOpts(unittest.TestCase):
    def test_scheduler_timezone_normalizes_calcutta(self):
        from scheduler.jobs import _scheduler_timezone

        with patch.dict(os.environ, {"TZ": "Asia/Calcutta"}):
            self.assertEqual(str(_scheduler_timezone()), "Asia/Kolkata")

    def test_ydl_opts_honor_proxy_and_ca_env(self):
        from instagram.watcher import _ydl_opts

        env = {"https_proxy": "http://proxy.example:3128",
               "SSL_CERT_FILE": "/tmp/ca-bundle.pem"}
        with patch.dict(os.environ, env, clear=False):
            opts = _ydl_opts(None, None)
        self.assertEqual(opts["proxy"], "http://proxy.example:3128")
        self.assertEqual(opts["compat_opts"], ["no-certifi"])


if __name__ == "__main__":
    unittest.main()
