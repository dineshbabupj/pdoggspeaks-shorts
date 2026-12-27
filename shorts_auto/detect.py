"""Detect new uploads on a source channel via its public YouTube RSS feed."""
from __future__ import annotations

import logging
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable

from .config import channel_source_ids
from .db import DB

log = logging.getLogger("shorts_auto.detect")

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


class DetectError(Exception):
    pass


def fetch_rss(channel_id: str, timeout: int = 20) -> list[dict[str, Any]]:
    url = RSS_URL.format(channel_id=channel_id)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; shorts-auto/1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as exc:  # network / HTTP
        raise DetectError(f"RSS fetch failed for {channel_id}: {exc}") from exc
    return parse_rss(raw)


def parse_rss(xml_bytes: bytes | str) -> list[dict[str, Any]]:
    if isinstance(xml_bytes, str):
        xml_bytes = xml_bytes.encode("utf-8")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise DetectError(f"Invalid RSS XML: {exc}") from exc
    entries: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", NS):
        vid = entry.findtext("yt:videoId", default="", namespaces=NS).strip()
        if not vid:
            continue
        title = (entry.findtext("atom:title", default="", namespaces=NS) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=NS) or "").strip()
        link_el = entry.find("atom:link[@rel='alternate']", NS)
        link = link_el.get("href") if link_el is not None else f"https://www.youtube.com/watch?v={vid}"
        group = entry.find("media:group", NS)
        description = ""
        if group is not None:
            description = (group.findtext("media:description", default="", namespaces=NS) or "").strip()
        entries.append(
            {
                "video_id": vid,
                "title": title,
                "published_at": published,
                "link": link or f"https://www.youtube.com/watch?v={vid}",
                "description": description,
                "source_channel_id": (entry.findtext("yt:channelId", default="", namespaces=NS) or "").strip() or None,
            }
        )
    return entries


def fetch_channel_entries(
    channel: dict,
    rss_fn: Callable[[str], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Fetch RSS entries for every source channel configured on *channel*.

    Single-source channels behave exactly like before. For multi-source
    channels the feeds are merged and de-duplicated by video_id (newest first).
    If one feed fails the remaining feeds are still used; DetectError is raised
    only when every source feed fails.
    """
    fn = rss_fn or fetch_rss
    ids = channel_source_ids(channel)
    if not ids:
        raise DetectError("No source channel IDs configured for this channel")
    if len(ids) == 1:
        cid = ids[0]
        return [{**e, "source_channel_id": cid} for e in fn(cid)]
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    errors: list[str] = []
    for cid in ids:
        try:
            entries = fn(cid)
        except Exception as exc:
            errors.append(f"{cid}: {exc}")
            log.warning("RSS fetch failed for source %s: %s", cid, exc)
            continue
        for entry in entries or []:
            vid = str(entry.get("video_id") or "").strip()
            if not vid or vid in seen:
                continue
            seen.add(vid)
            # Remember which configured source feed this video came from so the
            # per-source daily cap can be enforced later.
            merged.append({**entry, "source_channel_id": cid})
    if errors and len(errors) == len(ids):
        raise DetectError("; ".join(errors))
    merged.sort(key=lambda e: str(e.get("published_at") or ""), reverse=True)
    return merged


def detect_new_videos(db: DB, channel: dict, entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Store unseen RSS entries in the DB.

    On the very first check of a channel, existing uploads are recorded as
    `skipped` (unless process_backlog is true) so the pipeline starts from the
    next new video instead of processing years of old uploads.
    """
    name = channel["name"]
    if entries is None:
        entries = fetch_channel_entries(channel)
    ids = channel_source_ids(channel)
    fallback_source = ids[0] if len(ids) == 1 else None
    boot_key = f"bootstrapped:{name}"
    first_time = db.get_kv(boot_key) is None
    process_backlog = bool(channel.get("process_backlog", False))
    new_count = 0
    skipped = 0
    for e in entries:
        status = "new"
        if first_time and not process_backlog:
            status = "skipped"
        source_id = e.get("source_channel_id") or fallback_source
        added = db.add_seen(
            name,
            e["video_id"],
            e.get("title", ""),
            e.get("published_at"),
            status=status,
            source_channel_id=source_id,
        )
        if added:
            if status == "new":
                new_count += 1
            else:
                skipped += 1
    if first_time:
        db.set_kv(boot_key, "1")
    return {
        "total_in_feed": len(entries),
        "new_videos": new_count,
        "bootstrap_skipped": skipped,
        "first_check": first_time,
        "entries": entries,
    }
