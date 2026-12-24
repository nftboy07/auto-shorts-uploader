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
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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


# ─────────────────────────────────────────────────────────────────────────────
# Muse connected-Instagram route (no cookies, own linked account only)
#
# On the Muse VM, anonymous instaloader/yt-dlp access to Instagram is
# blocked and there is no instagram_cookies.txt. The connected account
# (@aflah_muh_md) is readable via instagram-cli, which returns a direct
# downloadable video_url for most reels. This route is deliberately
# restricted to accounts returned by `instagram-cli accounts` (the user's
# own linked accounts); other usernames keep the cookies/instaloader path.
# Signed video_urls are never logged.
# ─────────────────────────────────────────────────────────────────────────────

def _instagram_cli_path() -> Optional[str]:
    candidate = os.getenv("INSTAGRAM_CLI", "/opt/hatch/bin/instagram-cli")
    return candidate if candidate and os.path.exists(candidate) else None


def _run_instagram_cli(args: List[str]) -> Optional[Dict[str, Any]]:
    cli = _instagram_cli_path()
    if not cli:
        return None
    try:
        proc = subprocess.run(
            [cli, *args], capture_output=True, text=True, timeout=60
        )
    except Exception as e:
        app_logger.warning(f"instagram-cli {' '.join(args[:1])} failed: {e}")
        return None
    if proc.returncode != 0:
        app_logger.warning(
            f"instagram-cli {args[0]} exited {proc.returncode}: "
            f"{(proc.stderr or proc.stdout)[:300]}"
        )
        return None
    try:
        data = json.loads(proc.stdout)
    except (ValueError, TypeError):
        app_logger.warning(f"instagram-cli {args[0]} returned non-JSON output")
        return None
    return data if isinstance(data, dict) else None


def _own_instagram_account(username: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Return the linked account matching username, or the first linked
    account when username is None. None if not linked / CLI unavailable."""
    data = _run_instagram_cli(["accounts"])
    if not data:
        return None
    accounts = data.get("accounts") or []
    if username is None:
        return accounts[0] if accounts else None
    wanted = username.lstrip("@").lower()
    for account in accounts:
        if str(account.get("username", "")).lower() == wanted:
            return account
    return None


def _reel_item_from_post(post: Dict[str, Any], username: str) -> Optional[Dict[str, Any]]:
    url = post.get("url") or ""
    match = REEL_URL_RE.search(url)
    shortcode = match.group(1) if match else str(post.get("post_id") or "")
    if not shortcode:
        return None
    return {
        "shortcode": shortcode,
        "url": url or f"https://www.instagram.com/reel/{shortcode}/",
        "post_id": str(post.get("post_id") or shortcode),
        "video_url": post.get("video_url"),
        "creator": post.get("username") or username,
        "caption": post.get("post_caption") or "",
        "source": "instagram-cli",
    }


def _fetch_reel_items_via_instagram_cli(
    username: str, limit: Optional[int], attest_rights: bool = False
) -> List[Dict[str, Any]]:
    """Reel items via connected Instagram, paginated.

    Own linked account: always allowed, no cookies. A non-linked username
    is only read when attest_rights is set (user attests they own the
    account, have permission, or the content is licensed/royalty-free).
    Reels with no direct video_url (e.g. licensed music) are kept; the
    downloader falls back to yt-dlp for those.
    """
    own = _own_instagram_account(username)
    account = own or (_own_instagram_account() if attest_rights else None)
    if not account:
        return []
    account_id = account.get("user_fbid") or account.get("user_id") or account.get("id")
    if not account_id:
        return []

    items: List[Dict[str, Any]] = []
    seen_ids = set()
    cursor: Optional[str] = None
    seen_cursors = set()
    page_size = 50 if limit is None else min(max(limit, 10), 50)
    while limit is None or len(items) < limit:
        args = [
            "posts",
            "--account-id", str(account_id),
            "--limit", str(page_size),
            "--post-types", "REEL",
        ]
        if not own:
            args += ["--username", username.lstrip("@")]
        if cursor:
            args += ["--after", cursor]
        data = _run_instagram_cli(args)
        if not data:
            break
        posts = data.get("posts") or []
        new_on_page = 0
        for post in posts:
            item = _reel_item_from_post(post, username)
            if not item or item["post_id"] in seen_ids:
                continue
            seen_ids.add(item["post_id"])
            items.append(item)
            new_on_page += 1
            if limit is not None and len(items) >= limit:
                break
        cursor = data.get("next_cursor")
        if (
            not data.get("has_next_page")
            or not cursor
            or cursor in seen_cursors
            or new_on_page == 0
        ):
            break
        seen_cursors.add(cursor)
    if items:
        app_logger.info(
            f"instagram-cli returned {len(items)} reel(s) for @{username}"
        )
    return items[:limit] if limit is not None else items


def _fetch_reel_item_by_url_via_instagram_cli(reel_url: str) -> Optional[Dict[str, Any]]:
    account = _own_instagram_account()
    if not account:
        return None
    account_id = account.get("user_fbid") or account.get("user_id") or account.get("id")
    if not account_id:
        return None
    data = _run_instagram_cli(
        ["post", "--account-id", str(account_id), "--url", reel_url]
    )
    if not data:
        return None
    for post in data.get("posts") or []:
        item = _reel_item_from_post(post, str(post.get("username") or ""))
        if item and item["video_url"]:
            return item
    return None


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


def fetch_reel_items_for_username(
    username: str,
    limit: Optional[int] = 5,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    cookies_resolved: bool = False,
    attest_rights: bool = False,
) -> List[Dict[str, Any]]:
    """
    Fetch up to `limit` recent downloadable reel items for a username.
    If `limit` is None, fetches all available reels.

    Order: (1) Muse connected Instagram (own linked account, or a
    non-linked account with attest_rights), no cookies needed;
    (2) Instagram private API when cookies are available;
    (3) instaloader anonymous fallback.
    """
    items = _fetch_reel_items_via_instagram_cli(username, limit, attest_rights)
    if items:
        return items

    effective_cookies = cookies_path if cookies_resolved else (
        cookies_path or _find_cookies_path()
    )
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
                pairs = pairs[:limit] if limit is not None else pairs
                return [
                    {"shortcode": code, "url": url, "post_id": code,
                     "video_url": None, "creator": username, "caption": "",
                     "source": "cookies-api", "cookies_path": effective_cookies}
                    for code, url in pairs
                ]

    return [
        {"shortcode": code, "url": url, "post_id": code,
         "video_url": None, "creator": username, "caption": "",
         "source": "instaloader"}
        for code, url in _fetch_reels_instaloader(username, limit)
    ]


def fetch_reels_for_username(
    username: str,
    limit: Optional[int] = 5,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Back-compat wrapper returning (shortcode, url) pairs."""
    return [
        (str(item["shortcode"]), str(item["url"]))
        for item in fetch_reel_items_for_username(
            username, limit=limit, cookies_path=cookies_path, proxy=proxy
        )
    ]


def _download_direct(video_url: str, dest: Path, proxy: Optional[str] = None) -> bool:
    """Stream a direct (signed) video URL to dest. URL is never logged."""
    import requests

    proxies = {"http": proxy, "https": proxy} if proxy else None
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with requests.get(video_url, stream=True, timeout=120, proxies=proxies) as resp:
            resp.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
        if tmp.stat().st_size == 0:
            raise IOError("downloaded file is empty")
        tmp.replace(dest)
        return True
    except Exception as e:
        print(f"  [warn] Direct download failed for {dest.name}: {type(e).__name__}: {e}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def download_and_prepare(
    shortcode: str,
    reel_url: str,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    skip_existing: bool = True,
    direct_url: Optional[str] = None,
    post_id: Optional[str] = None,
    creator_hint: Optional[str] = None,
    caption_hint: Optional[str] = None,
    record: bool = True,
    out_dir: Optional[Path] = None,
) -> Optional[Dict[str, object]]:
    """
    Download a single Reel, trim to <= 60s if needed, and deduplicate.
    Saves to DB unless record=False (dry-run must not queue an upload).
    Returns a dict with video metadata on success, or None if skipped/failed.
    """
    vid_key = post_id or shortcode
    if skip_existing and (video_exists(shortcode) or video_exists(vid_key)):
        print(f"  [skip] {shortcode} already processed previously.")
        return None

    out_path = Path(out_dir) if out_dir else DOWNLOADS_DIR
    out_path.mkdir(parents=True, exist_ok=True)

    info: Optional[Dict[str, Any]] = None
    if direct_url:
        dest = out_path / f"{vid_key}.mp4"
        if _download_direct(direct_url, dest, proxy):
            info = {
                "id": vid_key,
                "ext": "mp4",
                "uploader": creator_hint,
                "description": caption_hint,
            }
        else:
            print("  [warn] Falling back to yt-dlp for this Reel.")
    if info is None:
        opts = _ydl_opts(cookies_path, proxy, out_dir=out_path)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(reel_url, download=True)
        except Exception as e:
            print(f"  [warn] yt-dlp failed for {reel_url}: {type(e).__name__}: {e}")
            return None
        if not info:
            print(f"  [warn] Could not fetch info for {reel_url}")
            return None
        # Prefer connector hints over yt-dlp's sparse metadata
        # (yt-dlp returns display name, connector returns the handle).
        if creator_hint:
            info["uploader"] = creator_hint
        if caption_hint and not info.get("description"):
            info["description"] = caption_hint

    vid_id = info.get("id") or shortcode
    ext = info.get("ext", "mp4")
    local_path = str(out_path / f"{vid_id}.{ext}")

    if not os.path.exists(local_path):
        candidates = [
            c for c in out_path.glob(f"{vid_id}.*")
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
        trimmed_path = str(out_path / f"{vid_id}_trimmed.mp4")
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
    if record and skip_existing and file_hash_exists(file_hash):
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
        or creator_hint
        or "unknown"
    )
    caption = (
        info.get("description") or info.get("title") or caption_hint
        or f"Reel by @{creator}"
    )

    if record and not video_exists(vid_id):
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
    parser.add_argument(
        "--attest-rights",
        action="store_true",
        help="Attest you own the target account, have permission, or the "
             "content is licensed/royalty-free. Required to read a "
             "non-linked account via connected Instagram.",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Download directory (default: downloads/).",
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

    # Cookies are resolved lazily: the connected-Instagram route for the
    # user's own account needs none, and warning about a missing cookies
    # file on that path is misleading.
    cookies_path = args.cookies

    if kind == "url":
        reel_url = f"https://www.instagram.com/reel/{value}/"
        print(f"Fetching Reel: {reel_url}")
        direct_item = _fetch_reel_item_by_url_via_instagram_cli(reel_url)
        if not direct_item and not cookies_path:
            cookies_path = _find_cookies_path()
        reel_items: List[Dict[str, Any]] = [
            direct_item
            or {"shortcode": value, "url": reel_url, "post_id": value,
                "video_url": None, "creator": "", "caption": "",
                "source": "yt-dlp"}
        ]
    else:
        limit: Optional[int] = None if (args.all or args.limit <= 0) else args.limit
        if limit is None:
            print(f"Fetching all available Reels from @{value}...")
        else:
            print(f"Fetching up to {limit} recent Reels from @{value}...")
        reel_items = fetch_reel_items_for_username(
            username=value,
            limit=limit,
            cookies_path=cookies_path,
            proxy=args.proxy,
            attest_rights=args.attest_rights,
        )
        if not reel_items:
            print(
                f"Could not find any downloadable Reels for @{value}.\n"
                "Own linked accounts are read via connected Instagram (no cookies). "
                "For an account you own or have permission for, pass --attest-rights. "
                "Otherwise export Instagram cookies to config/instagram_cookies.txt "
                "(or pass --cookies); anonymous instaloader access is blocked.",
                file=sys.stderr,
            )
            return 1
        print(f"Found {len(reel_items)} Reel(s).")

    uploaded_count = 0
    downloaded_count = 0

    for idx, reel in enumerate(reel_items, start=1):
        reel_url = str(reel["url"])
        print(f"\n[{idx}/{len(reel_items)}] Processing {reel_url}")
        item = download_and_prepare(
            shortcode=str(reel["shortcode"]),
            reel_url=reel_url,
            cookies_path=reel.get("cookies_path") or cookies_path,
            proxy=args.proxy,
            skip_existing=not args.force and not args.dry_run,
            direct_url=reel.get("video_url"),
            post_id=str(reel.get("post_id") or reel["shortcode"]),
            creator_hint=reel.get("creator") or None,
            caption_hint=reel.get("caption") or None,
            record=not args.dry_run,
            out_dir=Path(args.out_dir) if args.out_dir else None,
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
