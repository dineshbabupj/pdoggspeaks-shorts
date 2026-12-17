"""YouTube Data API v3: OAuth refresh, resumable Shorts upload, comments, stats.

Every call that spends quota goes through QuotaTracker so the pipeline can
never silently exceed a project's 10,000 units/day.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import ChannelConfig
from .scheduling import QuotaTracker
from .util import iso

log = logging.getLogger("shorts_auto.youtube")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.readonly",
]
TOKEN_URI = "https://oauth2.googleapis.com/token"
UPLOAD_COST = 1600
COMMENT_COST = 50
LIST_COST = 1


class YouTubeError(Exception):
    pass


class UploadFailed(YouTubeError):
    pass


def build_youtube_client(channel: ChannelConfig):
    """Build an authenticated API client from the channel's refresh token secret."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
    except Exception as exc:
        raise YouTubeError("google-api-python-client / google-auth are not installed") from exc
    client_id = channel.require_env("destination.client_id_secret")
    client_secret = channel.require_env("destination.client_secret_secret")
    refresh_token = channel.require_env("destination.refresh_token_secret")
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=SCOPES,
    )
    try:
        creds.refresh(Request())
    except Exception as exc:
        raise YouTubeError(
            f"OAuth refresh failed for channel '{channel.name}': {exc}. "
            "Re-run scripts/oauth_setup.py and update the refresh-token secret."
        ) from exc
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def build_upload_body(
    title: str,
    description: str,
    tags: list[str],
    publish_at: datetime | None,
    channel: ChannelConfig,
    language: str = "en",
) -> dict[str, Any]:
    dest = channel.get("destination") or {}
    status: dict[str, Any] = {
        "selfDeclaredMadeForKids": bool(dest.get("made_for_kids", False)),
    }
    if publish_at is not None:
        # Scheduled publishing requires the video to start as private.
        status["privacyStatus"] = "private"
        status["publishAt"] = iso(publish_at)
    else:
        status["privacyStatus"] = str(dest.get("privacy_when_not_scheduled", "private"))
    snippet: dict[str, Any] = {
        "title": title,
        "description": description,
        "tags": tags,
        "categoryId": str(dest.get("category_id", "24")),
        "defaultLanguage": str(language),
        "defaultAudioLanguage": str(language),
    }
    return {"snippet": snippet, "status": status}


def upload_short(
    youtube: Any,
    video_path: str | Path,
    metadata: dict[str, Any],
    publish_at: datetime | None,
    channel: ChannelConfig,
    quota: QuotaTracker | None = None,
    now: datetime | None = None,
    max_retries: int = 4,
) -> dict[str, Any]:
    """Resumable upload of one Short. Returns {video_id, quota_units, privacy, publish_at}."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    path = Path(video_path)
    if not path.exists():
        raise UploadFailed(f"Video file not found: {path}")
    body = build_upload_body(
        metadata["title"], metadata["description"], metadata.get("tags", []), publish_at, channel,
        language=str(metadata.get("language") or channel.language),
    )
    if quota is not None:
        # Check before spending anything (raises QuotaExceeded without charging on failure to pay).
        if not quota.can_spend(UPLOAD_COST, now):
            from .scheduling import QuotaExceeded

            raise QuotaExceeded(
                f"Not enough YouTube quota left on project '{quota.project}': "
                f"need {UPLOAD_COST}, have {quota.remaining(now)}"
            )
        quota.spend(UPLOAD_COST, now)
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    try:
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        retries = 0
        while response is None:
            try:
                _status, response = request.next_chunk()
            except HttpError as exc:
                code = int(getattr(exc.resp, "status", 0) or 0)
                if code in (500, 502, 503, 504, 429) and retries < max_retries:
                    retries += 1
                    sleep_s = min(30, 2 ** retries)
                    log.warning("Upload chunk error %s, retrying in %ss", code, sleep_s)
                    time.sleep(sleep_s)
                    continue
                reason = ""
                try:
                    reason = exc.content.decode("utf-8", "ignore")[:400]
                except Exception:
                    pass
                raise UploadFailed(f"YouTube upload failed (HTTP {code}): {reason}") from exc
            except Exception as exc:
                raise UploadFailed(f"YouTube upload failed: {exc}") from exc
    finally:
        # MediaFileUpload opens the file handle in __init__; release it so Windows can clean up.
        fd = getattr(media, "_fd", None)
        if fd is not None:
            try:
                fd.close()
            except Exception:
                pass
    video_id = response.get("id") if isinstance(response, dict) else None
    if not video_id:
        raise UploadFailed(f"YouTube upload returned no video id: {str(response)[:200]}")
    return {
        "video_id": video_id,
        "quota_units": UPLOAD_COST,
        "privacy": body["status"].get("privacyStatus"),
        "publish_at": body["status"].get("publishAt"),
    }


def post_comment(youtube: Any, video_id: str, text: str, quota: QuotaTracker | None = None, now: datetime | None = None) -> str | None:
    """Post the top-level comment pointing to the full video. Returns comment id."""
    if not text.strip():
        return None
    if quota is not None and not quota.can_spend(COMMENT_COST, now):
        raise YouTubeError("Not enough quota to post the comment")
    body = {
        "snippet": {
            "videoId": video_id,
            "topLevelComment": {"snippet": {"textOriginal": text[:9000]}},
        }
    }
    resp = youtube.commentThreads().insert(part="snippet", body=body).execute()
    if quota is not None:
        quota.spend(COMMENT_COST, now)
    return resp.get("id") if isinstance(resp, dict) else None


def fetch_video_stats(youtube: Any, video_ids: list[str], quota: QuotaTracker | None = None, now: datetime | None = None) -> dict[str, dict[str, int]]:
    """views/likes for up to 50 video IDs per call (1 quota unit per call)."""
    out: dict[str, dict[str, int]] = {}
    ids = [v for v in dict.fromkeys(video_ids) if v]
    for i in range(0, len(ids), 50):
        chunk = ids[i : i + 50]
        resp = youtube.videos().list(part="statistics", id=",".join(chunk)).execute()
        if quota is not None:
            quota.spend(LIST_COST, now)
        for item in resp.get("items", []):
            stats = item.get("statistics") or {}
            out[item["id"]] = {
                "views": int(stats.get("viewCount") or 0),
                "likes": int(stats.get("likeCount") or 0),
            }
    return out


def resolve_channel_id(youtube: Any, handle_or_url: str) -> str | None:
    """Resolve @handle / channel URL to a channel ID via channels.list(forHandle=...)."""
    import re

    m = re.search(r"@([\w.\-]+)", handle_or_url)
    handle = m.group(1) if m else handle_or_url.lstrip("@")
    resp = youtube.channels().list(part="id", forHandle=handle).execute()
    items = resp.get("items") or []
    return items[0]["id"] if items else None
