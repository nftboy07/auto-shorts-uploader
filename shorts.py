#!/usr/bin/env python3
"""
Simple 1-command CLI to download Instagram Reels from a username (or Reel URL)
and upload them to YouTube Shorts.

Examples:
    python3 shorts.py @cristiano
    python3 shorts.py cristiano --limit 3
    python3 shorts.py https://www.instagram.com/reel/ABC123xyz/
    python3 shorts.py @cristiano --download-only
    python3 shorts.py @cristiano --dry-run
"""
import argparse
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import yt_dlp

from config import secrets
from database import add_video, file_hash_exists, video_exists
from instagram.watcher import (
    DOWNLOADS_DIR,
    _find_cookies_path,
    _get_reels_fallback_feed,
    _get_reels_from_api,
    _get_user_id,
    _ydl_opts,
)
from utils import (
    app_logger,
    calculate_file_hash,
    get_video_metadata,
    trim_video,
)
from youtube.metadata_generator import generate_metadata_fallback, generate_shorts_metadata
from youtube.uploader import get_youtube_service, upload_short

REEL_URL_RE = re.compile(
    r"https?://(?:www\.)?instagram\.com/(?:reel|reels|p)/([A-Za-z0-9_-]+)"
)
PROFILE_URL_RE = re.compile(
    r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]+)/?(?:\?.*)?$"
)


def parse_target(target: str) -> Tuple[str, str]:
    """
    Parse a user-supplied target into ('url', shortcode) or ('username', username).
    """
    cleaned = target.strip()
    reel_match = REEL_URL_RE.search(cleaned)
    if reel_match:
        return ("url", reel_match.group(1))

    profile_match = PROFILE_URL_RE.match(cleaned)
    if profile_match:
        return ("username", profile_match.group(1).lstrip("@"))

    return ("username", cleaned.lstrip("@").strip("/"))


def _fetch_reels_instaloader(username: str, limit: Optional[int]) -> List[Tuple[str, str]]:
    """Fallback public profile scraper using instaloader (no cookies required)."""
    try:
        import instaloader
    except ImportError:
        return []

    loader = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        quiet=True,
    )

    results: List[Tuple[str, str]] = []
    try:
        profile = instaloader.Profile.from_username(loader.context, username)
        for post in profile.get_posts():
            if getattr(post, "is_video", False):
                code = post.shortcode
                results.append((code, f"https://www.instagram.com/reel/{code}/"))
                if limit is not None and len(results) >= limit:
                    break
    except Exception as e:
        app_logger.warning(f"Instaloader fallback failed for @{username}: {e}")
    return results


def fetch_reels_for_username(
    username: str,
    limit: Optional[int] = 5,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """
    Fetch up to `limit` recent reel (shortcode, url) pairs for an Instagram username.
    If `limit` is None, fetches all available reels.
    Uses Instagram private API when cookies are available, falling back to instaloader.
    """
    effective_cookies = cookies_path or _find_cookies_path()
    api_limit = limit if limit is not None else 10000

    if effective_cookies:
        user_id = _get_user_id(username, effective_cookies, proxy)
        if user_id:
            pairs = _get_reels_from_api(user_id, username, effective_cookies, api_limit, proxy)
            if not pairs:
                pairs = _get_reels_fallback_feed(
                    user_id, username, effective_cookies, min(api_limit, 50), proxy
                )
            if pairs:
                return pairs[:limit] if limit is not None else pairs

    return _fetch_reels_instaloader(username, limit)


def download_and_prepare(
    shortcode: str,
    reel_url: str,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    skip_existing: bool = True,
) -> Optional[Dict[str, object]]:
    """
    Download a single Reel, trim to <= 60s if needed, deduplicate, and save to DB.
    Returns a dict with video metadata on success, or None if skipped/failed.
    """
    if skip_existing and video_exists(shortcode):
        print(f"  [skip] {shortcode} already processed previously.")
        return None

    DOWNLOADS_DIR.mkdir(exist_ok=True)
    opts = _ydl_opts(cookies_path, proxy)

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(reel_url, download=True)
        if not info:
            print(f"  [warn] Could not fetch info for {reel_url}")
            return None

    vid_id = info.get("id") or shortcode
    ext = info.get("ext", "mp4")
    local_path = str(DOWNLOADS_DIR / f"{vid_id}.{ext}")

    if not os.path.exists(local_path):
        candidates = [
            c for c in DOWNLOADS_DIR.glob(f"{vid_id}.*")
            if c.suffix in (".mp4", ".mkv", ".webm", ".mov")
        ]
        if candidates:
            local_path = str(candidates[0])
        else:
            print(f"  [warn] Downloaded file missing for {vid_id}")
            return None

    metadata = get_video_metadata(local_path)
    if not metadata:
        print(f"  [warn] Could not inspect video metadata for {vid_id}; removing.")
        try:
            os.remove(local_path)
        except OSError:
            pass
        return None

    duration = float(metadata["duration"])
    if duration > 60.0:
        trimmed_path = str(DOWNLOADS_DIR / f"{vid_id}_trimmed.mp4")
        print(f"  [trim] {vid_id} is {duration:.1f}s (>60s), trimming to 60s...")
        if trim_video(local_path, trimmed_path, 60.0):
            try:
                os.remove(local_path)
            except OSError:
                pass
            local_path = trimmed_path
            metadata = get_video_metadata(local_path)
            if not metadata:
                return None
            duration = float(metadata["duration"])
        else:
            print(f"  [warn] Failed to trim {vid_id}; skipping.")
            try:
                os.remove(local_path)
            except OSError:
                pass
            return None

    file_hash = calculate_file_hash(local_path)
    if skip_existing and file_hash_exists(file_hash):
        print(f"  [skip] {vid_id} has duplicate video content.")
        try:
            os.remove(local_path)
        except OSError:
            pass
        return None

    creator = (
        info.get("uploader")
        or info.get("uploader_id")
        or info.get("channel")
        or "unknown"
    )
    caption = info.get("description") or info.get("title") or f"Reel by @{creator}"

    if not video_exists(vid_id):
        add_video(
            video_id=vid_id,
            creator=str(creator),
            caption=str(caption)[:500],
            duration=duration,
            file_hash=file_hash,
            local_path=local_path,
        )

    return {
        "video_id": vid_id,
        "local_path": local_path,
        "creator": str(creator),
        "caption": str(caption),
        "duration": duration,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shorts.py",
        description="Download Instagram Reels from a username (or Reel URL) and upload them to YouTube Shorts.",
    )
    parser.add_argument(
        "target",
        help="Instagram username (e.g. @cristiano) or a specific Reel URL.",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=int,
        default=5,
        help="Max number of recent Reels to download when target is a username (default: 5; 0 = all).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Download all available Reels from the account (same as --limit 0).",
    )
    parser.add_argument(
        "--privacy",
        choices=["public", "unlisted", "private"],
        default=None,
        help="YouTube upload privacy status (overrides config/settings.yaml).",
    )
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="Download and trim Reels to downloads/ without uploading to YouTube.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Download Reels and preview generated YouTube metadata without uploading.",
    )
    parser.add_argument(
        "--no-ai",
        action="store_true",
        help="Use local title/description template instead of Gemini AI.",
    )
    parser.add_argument(
        "--cookies",
        default=None,
        help="Optional path to Netscape-format instagram_cookies.txt.",
    )
    parser.add_argument(
        "--proxy",
        default=None,
        help="Optional HTTP/SOCKS proxy URL.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download/process even if the Reel is already in the local database.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    kind, value = parse_target(args.target)
    if not value:
        print("Error: please provide a valid Instagram username or Reel URL.", file=sys.stderr)
        return 1

    should_upload = not args.download_only and not args.dry_run
    if should_upload:
        if not get_youtube_service():
            print(
                "\nYouTube is not authorized yet.\n"
                f"1. Put your Google OAuth client secrets at: {secrets.YOUTUBE_CLIENT_SECRETS_FILE}\n"
                "2. Run: python3 auth_youtube.py\n"
                "   (Or pass --download-only / --dry-run to test downloading first.)",
                file=sys.stderr,
            )
            return 1

    cookies_path = args.cookies or _find_cookies_path()

    if kind == "url":
        reel_pairs = [(value, f"https://www.instagram.com/reel/{value}/")]
        print(f"Fetching Reel: {reel_pairs[0][1]}")
    else:
        limit: Optional[int] = None if (args.all or args.limit <= 0) else args.limit
        if limit is None:
            print(f"Fetching all available Reels from @{value}...")
        else:
            print(f"Fetching up to {limit} recent Reels from @{value}...")
        reel_pairs = fetch_reels_for_username(
            username=value,
            limit=limit,
            cookies_path=cookies_path,
            proxy=args.proxy,
        )
        if not reel_pairs:
            print(
                f"Could not find any Reels for @{value}.\n"
                "If the account is private or Instagram blocked anonymous access, "
                "export your Instagram cookies to config/instagram_cookies.txt (or pass --cookies).",
                file=sys.stderr,
            )
            return 1
        print(f"Found {len(reel_pairs)} Reel(s).")

    uploaded_count = 0
    downloaded_count = 0

    for idx, (shortcode, reel_url) in enumerate(reel_pairs, start=1):
        print(f"\n[{idx}/{len(reel_pairs)}] Processing {reel_url}")
        item = download_and_prepare(
            shortcode=shortcode,
            reel_url=reel_url,
            cookies_path=cookies_path,
            proxy=args.proxy,
            skip_existing=not args.force,
        )
        if not item:
            continue

        downloaded_count += 1
        print(f"  [saved] {item['local_path']} ({item['duration']:.1f}s)")

        if args.download_only:
            continue

        if args.dry_run:
            use_ai = not args.no_ai
            meta = (
                generate_shorts_metadata(item["creator"], item["caption"])
                if use_ai
                else generate_metadata_fallback(item["creator"], item["caption"])
            )
            print(f"  [dry-run] Title: {meta['title']}")
            print(f"  [dry-run] Tags:  {meta['tags']}")
            continue

        print("  [upload] Uploading to YouTube Shorts...")
        youtube_id = upload_short(
            video_id=str(item["video_id"]),
            local_path=str(item["local_path"]),
            creator=str(item["creator"]),
            original_caption=str(item["caption"]),
            privacy_status=args.privacy,
            use_ai=not args.no_ai,
        )
        if youtube_id:
            uploaded_count += 1
            print(f"  [done] https://youtube.com/shorts/{youtube_id}")
        else:
            print(f"  [error] Failed to upload {item['video_id']} to YouTube.")

    print(
        f"\nSummary: {downloaded_count} downloaded"
        + (f", {uploaded_count} uploaded to YouTube Shorts." if should_upload else ".")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
