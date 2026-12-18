#!/usr/bin/env python3
"""Update the YouTube channel description / keywords / country / language (and optional banner).

Uses the same OAuth client + per-channel refresh token as the uploader. Reads
values from the environment variables named in channels/<name>.yaml (so it works
both locally with env vars and on the InstaBox machine after sourcing secrets.env).

Usage:
  python scripts/update_channel.py --channel savukku \\
      --title "Dinesh" --description-file channel_description.txt --country IN \\
      --default-language ta --keywords-file channel_keywords.txt

  python scripts/update_channel.py --channel savukku --banner output/branding_dinesh/banner.png

For the full idempotent optimisation (metadata + banner + watermark + playlists
+ channel sections) use scripts/optimize_channel.py instead.

Note: YouTube's Data API ignores snippet.title on channels.update; the channel
name, handle, avatar, links and default upload settings are Studio-only.

Never prints tokens or client secrets.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shorts_auto.channel_optimization import keywords_too_long, merge_branding_channel, normalize_keywords  # noqa: E402
from shorts_auto.config import load_config  # noqa: E402

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"


class ChannelUpdateError(Exception):
    pass


def _access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    r = requests.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if r.status_code != 200 or "access_token" not in r.json():
        raise ChannelUpdateError(f"OAuth token refresh failed (HTTP {r.status_code})")
    return str(r.json()["access_token"])


def _auth_get(url: str, headers: dict[str, str], params: dict[str, Any] | None = None) -> dict[str, Any]:
    r = requests.get(url, headers=headers, params=params or {}, timeout=30)
    if r.status_code != 200:
        raise ChannelUpdateError(f"GET {url} failed (HTTP {r.status_code}): {r.text[:300]}")
    return r.json()


def _my_channel(headers: dict[str, str]) -> dict[str, Any]:
    data = _auth_get(f"{API}/channels", headers, {"part": "id,snippet,brandingSettings", "mine": "true"})
    items = data.get("items") or []
    if not items:
        raise ChannelUpdateError("The refresh token is not authorized for any YouTube channel")
    return items[0]


def _normalize_keywords(raw: str) -> str:
    """YouTube expects a space-separated list; quote multi-word keywords."""
    return normalize_keywords(raw)


def update_channel(
    *,
    channel_name: str,
    title: str | None = None,
    description: str | None = None,
    keywords: str | None = None,
    country: str | None = None,
    default_language: str | None = None,
    banner: Path | None = None,
) -> dict[str, Any]:
    app = load_config(ROOT)
    ch = app.channels.get(channel_name)
    if ch is None:
        raise ChannelUpdateError(f"Unknown channel '{channel_name}'. Known: {', '.join(app.channels)}")
    client_id = os.environ.get(str(ch.get_path("destination.client_id_secret", "YT_CLIENT_ID")), "")
    client_secret = os.environ.get(str(ch.get_path("destination.client_secret_secret", "YT_CLIENT_SECRET")), "")
    refresh = os.environ.get(str(ch.get_path("destination.refresh_token_secret", "")), "")
    if not client_id or not client_secret or not refresh:
        raise ChannelUpdateError("Missing OAuth client id/secret/refresh token in environment")
    headers = {"Authorization": "Bearer " + _access_token(client_id, client_secret, refresh)}
    current = _my_channel(headers)
    cid = str(current["id"])
    expected = str(ch.get_path("destination.channel_id", ""))
    if expected and cid != expected:
        raise ChannelUpdateError(
            f"Refresh token belongs to channel {cid}, but channels/{channel_name}.yaml expects {expected} - refusing to update"
        )

    branding = current.get("brandingSettings") or {}
    channel_branding = merge_branding_channel(
        branding.get("channel") or {},
        description=description,
        keywords=keywords,
        country=country,
        default_language=default_language,
    )
    if keywords_too_long(str(channel_branding.get("keywords") or "")):
        raise ChannelUpdateError("Keywords exceed YouTube's 500-byte channel keyword limit")

    body = {"id": cid, "brandingSettings": {"channel": channel_branding}}
    if "image" in branding:
        body["brandingSettings"]["image"] = branding["image"]
    r = requests.put(
        f"{API}/channels",
        headers={**headers, "Content-Type": "application/json"},
        params={"part": "brandingSettings"},
        json=body,
        timeout=30,
    )
    if r.status_code not in (200, 204):
        raise ChannelUpdateError(f"channels.update failed (HTTP {r.status_code}): {r.text[:400]}")

    result: dict[str, Any] = {"channel_id": cid, "title": channel_branding.get("title")}

    if banner is not None:
        if not banner.is_file():
            raise ChannelUpdateError(f"Banner file not found: {banner}")
        with banner.open("rb") as fh:
            up = requests.post(
                f"{UPLOAD_API}/channelBanners/insert",
                headers={**headers, "Content-Type": "image/png"},
                params={"uploadType": "media"},
                data=fh.read(),
                timeout=60,
            )
        if up.status_code not in (200, 201):
            raise ChannelUpdateError(f"channelBanners.insert failed (HTTP {up.status_code}): {up.text[:400]}")
        banner_url = (up.json().get("url") or "")
        if not banner_url:
            raise ChannelUpdateError("channelBanners.insert returned no banner URL")
        # The new banner URL must be written back to brandingSettings.image.
        refreshed = _my_channel(headers)
        b2 = dict((refreshed.get("brandingSettings") or {}).get("channel") or {})
        body2 = {
            "id": cid,
            "brandingSettings": {
                "channel": b2,
                "image": {"bannerExternalUrl": banner_url},
            },
        }
        r2 = requests.put(
            f"{API}/channels",
            headers={**headers, "Content-Type": "application/json"},
            params={"part": "brandingSettings"},
            json=body2,
            timeout=30,
        )
        if r2.status_code not in (200, 204):
            raise ChannelUpdateError(f"banner update failed (HTTP {r2.status_code}): {r2.text[:400]}")
        result["banner_updated"] = True

    after = _my_channel(headers)
    result["title"] = after.get("snippet", {}).get("title")
    result["handle"] = after.get("snippet", {}).get("customUrl")
    result["has_banner"] = bool((after.get("brandingSettings") or {}).get("image", {}).get("bannerExternalUrl"))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Update a channel's YouTube title / description / keywords / country / banner")
    ap.add_argument("--channel", required=True, help="Channel name in channels/*.yaml")
    ap.add_argument("--title", default=None)
    ap.add_argument("--description", default=None)
    ap.add_argument("--description-file", default=None, help="Read description from a UTF-8 text file")
    ap.add_argument("--keywords", default=None, help="Comma or space separated keywords")
    ap.add_argument("--keywords-file", default=None, help="Read keywords from a UTF-8 text file (one per line or comma separated)")
    ap.add_argument("--country", default=None, help="Two-letter country code, e.g. IN")
    ap.add_argument("--default-language", default=None, help="Channel default language code, e.g. ta")
    ap.add_argument("--banner", default=None, help="Path to a 2560x1440 (min 2048x1152, 16:9) PNG/JPG banner")
    args = ap.parse_args()
    description = args.description
    if args.description_file:
        description = Path(args.description_file).read_text(encoding="utf-8")
    keywords = args.keywords
    if args.keywords_file:
        keywords = Path(args.keywords_file).read_text(encoding="utf-8").replace("\n", ",")
    try:
        res = update_channel(
            channel_name=args.channel,
            title=args.title,
            description=description,
            keywords=keywords,
            country=args.country,
            default_language=args.default_language,
            banner=Path(args.banner) if args.banner else None,
        )
    except ChannelUpdateError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("Channel updated:", {k: v for k, v in res.items() if k != "banner_updated"}, "| banner_updated:", res.get("banner_updated"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
