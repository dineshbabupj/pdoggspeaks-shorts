#!/usr/bin/env python3
"""Idempotent YouTube channel optimisation for the API-managed parts.

What this script manages (and verifies):
  * brandingSettings.channel: description, keywords, country, defaultLanguage
  * banner image: upload via channelBanners.insert (--with-banner / --banner)
  * video watermark: uploaded via watermarks.set on first run / file change (or
    --with-watermark); tracked by sha256 in state/optimization/<channel>.json
    because the Data API has no watermarks.list method
  * topical playlists + adding the channel's uploads to them
  * channel sections: recentUploads / popularUploads / singlePlaylist

Desired values live under `optimization:` in channels/<channel>.yaml. Re-running
is safe: unchanged metadata is not rewritten and existing playlists/sections are
reused, so quota is only spent on writes that are actually needed.

Studio-only items (channel name, handle, avatar, links, contact email, Home-tab
layout / featured video, default upload settings) are NOT exposed by the YouTube
Data API; docs/channel-optimization.md lists them with exact steps. The handle,
description, keywords, country and language here are also set through Studio
where required.

Quota: every write call costs 50 units; list/get calls cost 1 unit each.

Usage (env: the secret names from channels/<name>.yaml, e.g. YT_CLIENT_ID,
YT_CLIENT_SECRET, YT_REFRESH_TOKEN_SAVUKKU):
  python scripts/optimize_channel.py --channel savukku --check
  python scripts/optimize_channel.py --channel savukku --dry-run
  python scripts/optimize_channel.py --channel savukku --with-banner --with-watermark
  python scripts/optimize_channel.py --channel savukku          # idempotent re-run

Never prints tokens or client secrets.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shorts_auto.channel_optimization import (  # noqa: E402
    find_playlist,
    keywords_equal,
    keywords_too_long,
    merge_branding_channel,
    normalize_keywords,
    section_exists,
)
from shorts_auto.config import load_config  # noqa: E402

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
WRITE_COST = 50


class OptimizeError(Exception):
    pass


# --------------------------------------------------------------------------- #
# auth + HTTP helpers
# --------------------------------------------------------------------------- #
def _access_token(channel: Any) -> str:
    client_id = os.environ.get(str(channel.get_path("destination.client_id_secret", "YT_CLIENT_ID")), "")
    client_secret = os.environ.get(str(channel.get_path("destination.client_secret_secret", "YT_CLIENT_SECRET")), "")
    refresh = os.environ.get(str(channel.get_path("destination.refresh_token_secret", "")), "")
    if not client_id or not client_secret or not refresh:
        raise OptimizeError("Missing OAuth client id/secret/refresh token in environment")
    r = requests.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if r.status_code != 200 or "access_token" not in r.json():
        raise OptimizeError(f"OAuth token refresh failed (HTTP {r.status_code})")
    return str(r.json()["access_token"])


def _get(headers: dict[str, str], path: str, params: dict[str, Any] | None = None, *, allow_404: bool = False) -> Any:
    r = requests.get(f"{API}/{path}", headers=headers, params=params or {}, timeout=30)
    if allow_404 and r.status_code == 404:
        return None
    if r.status_code != 200:
        raise OptimizeError(f"GET {path} failed (HTTP {r.status_code}): {r.text[:300]}")
    return r.json()


def _write(headers: dict[str, str], method: str, path: str, params: dict[str, Any] | None = None, body: Any = None) -> Any:
    r = requests.request(
        method,
        f"{API}/{path}",
        headers={**headers, "Content-Type": "application/json"},
        params=params or {},
        json=body,
        timeout=30,
    )
    if r.status_code not in (200, 201, 204):
        raise OptimizeError(f"{method} {path} failed (HTTP {r.status_code}): {r.text[:400]}")
    return r.json() if r.text.strip() else {}


# --------------------------------------------------------------------------- #
# read current state
# --------------------------------------------------------------------------- #
def fetch_channel(headers: dict[str, str], channel_id: str) -> dict[str, Any]:
    data = _get(headers, "channels", {"part": "snippet,brandingSettings,contentDetails,statistics,status", "id": channel_id})
    items = data.get("items") or []
    if not items:
        raise OptimizeError(f"Channel {channel_id} not found")
    return items[0]


def marker_path(channel_name: str) -> Path:
    return ROOT / "state" / "optimization" / f"{channel_name}.json"


def load_marker(channel_name: str) -> dict[str, Any]:
    """Local record of API actions that YouTube does not expose for reading.

    The Data API has no watermarks.list method, so a marker keyed by the
    watermark file's sha256 prevents uploading the same watermark on every run.
    """
    path = marker_path(channel_name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_marker(channel_name: str, data: dict[str, Any]) -> Path:
    path = marker_path(channel_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def watermark_tracked(opt: dict[str, Any], marker: dict[str, Any]) -> bool:
    rel = opt.get("watermark")
    if not rel:
        return True
    path = _resolve_path(str(rel))
    if path is None or not path.is_file():
        return False
    return marker.get("watermark_sha256") == sha256_file(path)


def fetch_playlists(headers: dict[str, str], channel_id: str) -> list[dict[str, Any]]:
    data = _get(headers, "playlists", {"part": "snippet,status,contentDetails", "channelId": channel_id, "maxResults": 50})
    return list(data.get("items") or [])


def fetch_sections(headers: dict[str, str], channel_id: str) -> list[dict[str, Any]]:
    data = _get(headers, "channelSections", {"part": "snippet,contentDetails", "channelId": channel_id})
    items = list(data.get("items") or [])
    items.sort(key=lambda s: int((s.get("snippet") or {}).get("position") or 0))
    return items


def fetch_uploads(headers: dict[str, str], channel: dict[str, Any]) -> list[str]:
    uploads = (((channel.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")) or ""
    if not uploads:
        return []
    data = _get(headers, "playlistItems", {"part": "contentDetails", "playlistId": uploads, "maxResults": 50})
    return [str((it.get("contentDetails") or {}).get("videoId") or "") for it in (data.get("items") or []) if (it.get("contentDetails") or {}).get("videoId")]


def fetch_playlist_video_ids(headers: dict[str, str], playlist_id: str) -> list[str]:
    data = _get(
        headers,
        "playlistItems",
        {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50},
        allow_404=True,
    )
    if not data:
        return []
    return [str((it.get("contentDetails") or {}).get("videoId") or "") for it in (data.get("items") or []) if (it.get("contentDetails") or {}).get("videoId")]


def relevant_playlist_video_ids(
    headers: dict[str, str], playlists: list[dict[str, Any]], opt: dict[str, Any]
) -> dict[str, list[str]]:
    """Fetch items only for playlists referenced by optimization.playlists.

    Owned channel playlists can include special/system playlists whose
    playlistItems.list returns 404; unrelated playlists must not break a run.
    """
    wanted = {" ".join(str(spec.get("title") or "").split()).casefold() for spec in (opt.get("playlists") or [])}
    out: dict[str, list[str]] = {}
    for pl in playlists:
        title = " ".join(str((pl.get("snippet") or {}).get("title") or "").split()).casefold()
        if title in wanted:
            out[str(pl.get("id") or "")] = fetch_playlist_video_ids(headers, str(pl.get("id") or ""))
    return out


# --------------------------------------------------------------------------- #
# planning helpers
# --------------------------------------------------------------------------- #
def audit_report(state: dict[str, Any], opt: dict[str, Any], playlist_video_ids: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Build a compact, secret-free audit of the channel and pending work."""
    ch = state["channel"]
    snippet = ch.get("snippet") or {}
    branding = ch.get("brandingSettings") or {}
    bch = branding.get("channel") or {}
    desired_desc = str(opt.get("description") or "").strip()
    desired_keywords = normalize_keywords(opt.get("keywords"))
    desired_country = str(opt.get("country") or "").upper()
    desired_lang = str(opt.get("default_language") or "")
    desired_trailer = str(opt.get("featured_video") or "").strip()
    playlists = state.get("playlists") or []
    sections = state.get("sections") or []
    playlist_ids = {str((p.get("snippet") or {}).get("title") or ""): str(p.get("id") or "") for p in playlists}

    pending: list[str] = []
    if desired_desc and str(bch.get("description") or "").strip() != desired_desc:
        pending.append("description")
    if desired_keywords and not keywords_equal(bch.get("keywords"), desired_keywords):
        pending.append("keywords")
    if desired_country and str(bch.get("country") or "").upper() != desired_country:
        pending.append("country")
    if desired_lang and str(bch.get("defaultLanguage") or "") != desired_lang:
        pending.append("default_language")
    if desired_trailer and str(bch.get("unsubscribedTrailer") or "") != desired_trailer:
        pending.append("featured_video")
    wm = state.get("watermark") or {}
    wm_tracked = watermark_tracked(opt, wm)
    if not wm_tracked:
        pending.append("watermark")
    for spec in opt.get("playlists") or []:
        title = str(spec.get("title") or "")
        if find_playlist(playlists, title) is None:
            pending.append(f"playlist:{title}")
        elif spec.get("include_uploads", True) and playlist_video_ids is not None:
            missing = [v for v in (state.get("uploads") or []) if v not in playlist_video_ids.get(str(playlist_ids.get(title)), [])]
            if missing:
                pending.append(f"playlist_items:{title}")
    for spec in opt.get("sections") or []:
        if not section_exists(sections, spec, playlist_ids):
            pending.append(f"section:{spec.get('type')}:{spec.get('playlist') or spec.get('title') or ''}")

    return {
        "channel_id": ch.get("id"),
        "title": snippet.get("title"),
        "handle": snippet.get("customUrl"),
        "description": bch.get("description") or snippet.get("description"),
        "keywords": bch.get("keywords"),
        "country": bch.get("country") or snippet.get("country"),
        "default_language": bch.get("defaultLanguage") or snippet.get("defaultLanguage"),
        "banner_url": (branding.get("image") or {}).get("bannerExternalUrl", ""),
        "avatar_url": ((snippet.get("thumbnails") or {}).get("high") or {}).get("url", ""),
        "featured_video": bch.get("unsubscribedTrailer", ""),
        "watermark": {
            "tracked": wm_tracked,
            "sha256": wm.get("watermark_sha256", ""),
            "uploaded_at": wm.get("uploaded_at", ""),
        },
        "upload_count": len(state.get("uploads") or []),
        "uploads": state.get("uploads") or [],
        "playlists": [
            {
                "id": p.get("id"),
                "title": (p.get("snippet") or {}).get("title"),
                "privacy": (p.get("status") or {}).get("privacyStatus"),
                "items": (p.get("contentDetails") or {}).get("itemCount"),
                "video_ids": (playlist_video_ids or {}).get(str(p.get("id") or ""), []),
            }
            for p in playlists
        ],
        "sections": [
            {
                "id": s.get("id"),
                "type": (s.get("snippet") or {}).get("type"),
                "title": (s.get("snippet") or {}).get("title"),
                "position": (s.get("snippet") or {}).get("position"),
                "playlists": (s.get("contentDetails") or {}).get("playlists") or [],
            }
            for s in sections
        ],
        "pending": pending,
    }


# --------------------------------------------------------------------------- #
# apply steps
# --------------------------------------------------------------------------- #
def apply_metadata(
    headers: dict[str, str],
    channel: dict[str, Any],
    opt: dict[str, Any],
    *,
    banner_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    cid = str(channel["id"])
    branding = channel.get("brandingSettings") or {}
    current_b = branding.get("channel") or {}
    desired_b = merge_branding_channel(
        current_b,
        description=opt.get("description"),
        keywords=opt.get("keywords"),
        country=opt.get("country"),
        default_language=opt.get("default_language"),
        unsubscribed_trailer=opt.get("featured_video") or None,
    )
    if keywords_too_long(str(desired_b.get("keywords") or "")):
        raise OptimizeError("Keywords exceed YouTube's 500-byte channel keyword limit")

    changed: list[str] = []
    if str(current_b.get("description") or "").strip() != str(desired_b.get("description") or "").strip():
        changed.append("description")
    if not keywords_equal(current_b.get("keywords"), desired_b.get("keywords")):
        changed.append("keywords")
    if str(current_b.get("country") or "").upper() != str(desired_b.get("country") or "").upper():
        changed.append("country")
    if str(current_b.get("defaultLanguage") or "") != str(desired_b.get("defaultLanguage") or ""):
        changed.append("default_language")
    if str(current_b.get("unsubscribedTrailer") or "") != str(desired_b.get("unsubscribedTrailer") or ""):
        changed.append("featured_video")

    image = dict(branding.get("image") or {})
    banner_uploaded = False
    if banner_path is not None:
        if not banner_path.is_file():
            raise OptimizeError(f"Banner file not found: {banner_path}")
        changed.append("banner")
        if not dry_run:
            with banner_path.open("rb") as fh:
                raw = fh.read()
            up = requests.post(
                f"{UPLOAD_API}/channelBanners/insert",
                headers={**headers, "Content-Type": "image/png"},
                params={"uploadType": "media"},
                data=raw,
                timeout=60,
            )
            if up.status_code not in (200, 201):
                raise OptimizeError(f"channelBanners.insert failed (HTTP {up.status_code}): {up.text[:300]}")
            banner_url = str((up.json() or {}).get("url") or "")
            if not banner_url:
                raise OptimizeError("channelBanners.insert returned no banner URL")
            image["bannerExternalUrl"] = banner_url
            banner_uploaded = True

    if not changed:
        return {"metadata_updated": False, "changed": [], "banner_updated": False}
    if dry_run:
        return {"metadata_updated": False, "would_change": changed, "banner_updated": False}

    body: dict[str, Any] = {"id": cid, "brandingSettings": {"channel": desired_b}}
    if image:
        body["brandingSettings"]["image"] = image
    warnings: list[str] = []
    try:
        _write(headers, "PUT", "channels", {"part": "brandingSettings"}, body)
    except OptimizeError:
        if "featured_video" in changed:
            # The API rejects a non-public video as channel trailer; keep the
            # rest of the metadata update and report the trailer as pending.
            desired_b["unsubscribedTrailer"] = str(current_b.get("unsubscribedTrailer") or "")
            warnings.append("featured video rejected by API (must be public); skipped")
            changed.remove("featured_video")
            if not changed:
                return {"metadata_updated": False, "changed": [], "banner_updated": banner_uploaded, "warnings": warnings}
            _write(headers, "PUT", "channels", {"part": "brandingSettings"}, body)
        else:
            raise
    return {"metadata_updated": True, "changed": changed, "banner_updated": banner_uploaded, "warnings": warnings}


def apply_watermark(
    headers: dict[str, str],
    cid: str,
    path: Path,
    *,
    force: bool,
    current: dict[str, Any] | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    if current and not force:
        return {"watermark_updated": False, "reason": "already present"}
    if not path.is_file():
        raise OptimizeError(f"Watermark file not found: {path}")
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise OptimizeError(f"Watermark must be <= 1 MiB (got {len(raw)} bytes)")
    suffix = path.suffix.lower()
    mime = "image/png" if suffix == ".png" else ("image/jpeg" if suffix in (".jpg", ".jpeg") else "")
    if not mime:
        raise OptimizeError("Watermark must be PNG or JPEG")
    if suffix == ".png":
        if len(raw) < 24 or raw[:8] != b"\x89PNG\r\n\x1a\n":
            raise OptimizeError("Watermark file is not a valid PNG")
        width, height = struct.unpack(">II", raw[16:24])
        if width != height or not (150 <= width <= 1920):
            raise OptimizeError(f"Watermark must be square, 150..1920 px (got {width}x{height})")
    if dry_run:
        return {"watermark_updated": False, "would_update": True}

    meta = {
        "kind": "youtube#invideoBranding",
        "targetChannelId": cid,
        "timing": {"type": "offsetFromStart", "offsetMs": "0"},
    }
    boundary = "shorts-" + uuid.uuid4().hex
    payload = b"".join(
        [
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
            json.dumps(meta).encode("utf-8"),
            f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode(),
            raw,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    r = requests.post(
        f"{UPLOAD_API}/watermarks/set",
        headers={**headers, "Content-Type": f'multipart/related; boundary="{boundary}"'},
        params={"channelId": cid, "uploadType": "multipart"},
        data=payload,
        timeout=60,
    )
    if r.status_code not in (200, 201, 204):
        raise OptimizeError(f"watermarks.set failed (HTTP {r.status_code}): {r.text[:400]}")
    return {"watermark_updated": True}


def apply_playlists(
    headers: dict[str, str],
    cid: str,
    opt: dict[str, Any],
    playlists: list[dict[str, Any]],
    uploads: list[str],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    created: list[str] = []
    items_added: dict[str, list[str]] = {}
    by_title = {str((p.get("snippet") or {}).get("title") or ""): p for p in playlists}
    for spec in opt.get("playlists") or []:
        title = str(spec.get("title") or "").strip()
        if not title:
            continue
        existing = find_playlist(playlists, title)
        if existing is None:
            if dry_run:
                created.append(title)
                continue
            resp = _write(
                headers,
                "POST",
                "playlists",
                {"part": "snippet,status"},
                {
                    "snippet": {"title": title, "description": str(spec.get("description") or "")},
                    "status": {"privacyStatus": str(spec.get("privacy_status") or "public")},
                },
            )
            created.append(title)
            existing = resp
            playlists.append(resp)
            by_title[title] = resp
        pid = str(existing.get("id") or "")
        if not pid or not spec.get("include_uploads", True) or not uploads:
            continue
        current_ids = fetch_playlist_video_ids(headers, pid)
        missing = [v for v in uploads if v not in current_ids]
        if not missing:
            continue
        added: list[str] = []
        # Insert oldest-first at position 0 so newest upload ends up first.
        for vid in reversed(uploads):
            if vid not in missing:
                continue
            if dry_run:
                added.append(vid)
                continue
            _write(
                headers,
                "POST",
                "playlistItems",
                {"part": "snippet"},
                {
                    "snippet": {
                        "playlistId": pid,
                        "position": 0,
                        "resourceId": {"kind": "youtube#video", "videoId": vid},
                    }
                },
            )
            added.append(vid)
        if added:
            items_added[title] = added
    return {"playlists_created": created, "playlist_items_added": items_added}


def build_section_body(spec: dict[str, Any], position: int, playlists: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Return (request body, part param) for channelSections.insert."""
    stype = str(spec.get("type") or "")
    if stype not in ("recentUploads", "popularUploads", "singlePlaylist", "multiplePlaylists"):
        raise OptimizeError(f"Unsupported channel section type: {stype!r}")
    snippet: dict[str, Any] = {"type": stype, "position": int(position)}
    title = spec.get("title")
    body: dict[str, Any] = {"snippet": snippet}
    if stype in ("singlePlaylist", "multiplePlaylists", "multipleChannels"):
        names = [spec.get("playlist")] if stype == "singlePlaylist" else list(spec.get("playlists") or [])
        pids: list[str] = []
        for name in names:
            pl = find_playlist(playlists, str(name or ""))
            if pl is None:
                raise OptimizeError(f"Playlist for section not found: {name!r}")
            pids.append(str(pl["id"]))
        if title:
            snippet["title"] = str(title)
        body["contentDetails"] = {"playlists": pids}
        return body, "snippet,contentDetails"
    # recentUploads / popularUploads: title is optional and may be rejected by the API.
    if title:
        snippet["title"] = str(title)
    return body, "snippet"


def apply_sections(
    headers: dict[str, str],
    cid: str,
    opt: dict[str, Any],
    playlists: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    playlist_ids = {str((p.get("snippet") or {}).get("title") or ""): str(p.get("id") or "") for p in playlists}
    created: list[str] = []
    warnings: list[str] = []
    for idx, spec in enumerate(opt.get("sections") or []):
        if section_exists(sections, spec, playlist_ids):
            continue
        label = f"{spec.get('type')}:{spec.get('playlist') or spec.get('title') or ''}"
        if dry_run:
            created.append(label)
            continue
        body, part = build_section_body(spec, idx, playlists)
        try:
            resp = _write(headers, "POST", "channelSections", {"part": part}, body)
        except OptimizeError:
            # The Data API historically ignores/forbids snippet.title on auto sections.
            if body["snippet"].pop("title", None) is not None:
                warnings.append(f"section {label}: title rejected, retried without custom title")
                resp = _write(headers, "POST", "channelSections", {"part": part}, body)
            else:
                raise
        sections.append(resp)
        created.append(label)
    return {"sections_created": created, "warnings": warnings}


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def _resolve_path(rel: str | None) -> Path | None:
    if not rel:
        return None
    p = Path(rel)
    return p if p.is_absolute() else (ROOT / p)


def run(args: argparse.Namespace) -> int:
    app = load_config(ROOT)
    ch = app.channels.get(args.channel)
    if ch is None:
        raise OptimizeError(f"Unknown channel '{args.channel}'. Known: {', '.join(app.channels)}")
    cid = str(ch.get_path("destination.channel_id", ""))
    if not cid:
        raise OptimizeError(f"channels/{args.channel}.yaml has no destination.channel_id")
    opt = dict(ch.get("optimization") or {})
    if not opt:
        raise OptimizeError(f"channels/{args.channel}.yaml has no optimization: block")
    if getattr(args, "featured_video", None):
        opt["featured_video"] = args.featured_video
    headers = {"Authorization": "Bearer " + _access_token(ch)}

    channel = fetch_channel(headers, cid)
    marker = load_marker(args.channel)
    playlists = fetch_playlists(headers, cid)
    sections = fetch_sections(headers, cid)
    uploads = fetch_uploads(headers, channel)
    playlist_video_ids = relevant_playlist_video_ids(headers, playlists, opt)

    state = {"channel": channel, "watermark": marker, "playlists": playlists, "sections": sections, "uploads": uploads}
    report: dict[str, Any] = {"check": audit_report(state, opt, playlist_video_ids)}

    if args.check:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    banner_path = Path(args.banner) if args.banner else None
    if args.with_banner and banner_path is None:
        banner_path = _resolve_path(opt.get("banner"))
    if (args.with_banner or args.banner) and (banner_path is None or not banner_path.is_file()):
        raise OptimizeError(f"Banner not found for --with-banner: {banner_path or opt.get('banner')!r}")
    wm_path = Path(args.watermark) if args.watermark else _resolve_path(opt.get("watermark"))
    force_wm = bool(args.with_watermark or args.watermark)

    result: dict[str, Any] = {}
    if not args.no_metadata:
        result.update(apply_metadata(headers, channel, opt, banner_path=banner_path, dry_run=args.dry_run))
    if not args.no_watermark and wm_path is not None:
        if not wm_path.is_file():
            raise OptimizeError(f"Watermark file not found: {wm_path}")
        wm_sha = sha256_file(wm_path)
        need_wm = force_wm or marker.get("watermark_sha256") != wm_sha
        if need_wm:
            res = apply_watermark(headers, cid, wm_path, force=True, current=None, dry_run=args.dry_run)
            result.update(res)
            if res.get("watermark_updated") and not args.dry_run:
                marker = {
                    "watermark_sha256": wm_sha,
                    "watermark_file": str(opt.get("watermark") or wm_path.name),
                    "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "timing": {"type": "offsetFromStart", "offsetMs": "0"},
                }
                save_marker(args.channel, marker)
        else:
            result["watermark_updated"] = False
            result["watermark_skipped"] = "already tracked (sha256 match)"
    if not args.no_playlists:
        result.update(apply_playlists(headers, cid, opt, playlists, uploads, dry_run=args.dry_run))
    if not args.no_sections:
        result.update(apply_sections(headers, cid, opt, playlists, sections, dry_run=args.dry_run))
    report["applied"] = result
    report["dry_run"] = bool(args.dry_run)

    # Re-read and verify (skipped on dry-run since nothing changed).
    if not args.dry_run:
        channel2 = fetch_channel(headers, cid)
        marker2 = load_marker(args.channel)
        playlists2 = fetch_playlists(headers, cid)
        sections2 = fetch_sections(headers, cid)
        uploads2 = fetch_uploads(headers, channel2)
        pv2 = relevant_playlist_video_ids(headers, playlists2, opt)
        state2 = {"channel": channel2, "watermark": marker2, "playlists": playlists2, "sections": sections2, "uploads": uploads2}
        report["verified"] = audit_report(state2, opt, pv2)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        pending = report["verified"].get("pending") or []
        if pending and not args.allow_pending:
            print(f"WARNING: still pending after apply: {pending}", file=sys.stderr)
            return 2
        return 0

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Idempotent YouTube channel optimisation (API-managed parts)")
    ap.add_argument("--channel", required=True, help="Channel name in channels/*.yaml (e.g. savukku)")
    ap.add_argument("--check", action="store_true", help="Read-only audit + pending list (JSON)")
    ap.add_argument("--dry-run", action="store_true", help="Show what would change without writing")
    ap.add_argument("--with-banner", action="store_true", help="Upload the banner from optimization.banner")
    ap.add_argument("--banner", default=None, help="Banner image path (implies upload; default: optimization.banner)")
    ap.add_argument("--with-watermark", action="store_true", help="Re-upload the watermark even if the marker matches")
    ap.add_argument("--watermark", default=None, help="Watermark image path (implies upload even if already tracked)")
    ap.add_argument("--featured-video", default=None, help="Public video ID to use as channel trailer/featured video")
    ap.add_argument("--no-metadata", action="store_true", help="Skip brandingSettings metadata update")
    ap.add_argument("--no-watermark", action="store_true", help="Skip watermark step")
    ap.add_argument("--no-playlists", action="store_true", help="Skip playlist creation / item insertion")
    ap.add_argument("--no-sections", action="store_true", help="Skip channel section creation")
    ap.add_argument("--allow-pending", action="store_true", help="Do not fail (exit 2) when Studio-only items remain pending")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except OptimizeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
