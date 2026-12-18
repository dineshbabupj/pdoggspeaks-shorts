"""Pure helpers for YouTube channel optimisation (no network calls).

Used by scripts/update_channel.py and scripts/optimize_channel.py so keyword
formatting and playlist/section matching are deterministic and unit-testable.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

KEYWORDS_MAX_BYTES = 500


def normalize_keywords(raw: Any) -> str:
    """Format YouTube channel keywords (brandingSettings.channel.keywords).

    Accepts a YAML list of phrases or a comma/whitespace separated string.
    Multi-word phrases are wrapped in double quotes, as the YouTube Data API
    expects (e.g. ``"Savukku Shankar" "Tamil news" DMK``). A string that
    already contains double quotes is treated as pre-formatted and returned
    stripped.
    """
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        parts: list[str] = []
        for item in raw:
            parts.extend(str(item).replace(",", "\n").split("\n"))
    else:
        text = str(raw).strip()
        if not text:
            return ""
        if '"' in text:
            return " ".join(text.split())
        if "," in text or "\n" in text:
            parts = text.replace(",", "\n").split("\n")
        else:
            parts = text.split()
    cleaned: list[str] = []
    for part in parts:
        phrase = " ".join(str(part).replace('"', "").split())
        if not phrase:
            continue
        cleaned.append(f'"{phrase}"' if " " in phrase else phrase)
    return " ".join(cleaned)


def keywords_too_long(keywords: str) -> bool:
    """True when the formatted keyword string exceeds YouTube's 500-byte limit."""
    return len(keywords.encode("utf-8")) > KEYWORDS_MAX_BYTES


def canonical_keywords(keywords: Any) -> tuple[str, ...]:
    """Normalise a keywords string/list for equality checks.

    YouTube may return multi-word keywords with or without the surrounding
    double quotes, so quotes are stripped and whitespace collapsed before
    comparing. Order is preserved because it is user-visible in Studio.
    """
    if keywords is None:
        return ()
    raw_parts: list[str] = []
    if isinstance(keywords, (list, tuple)):
        for item in keywords:
            raw_parts.extend(str(item).replace(",", "\n").split("\n"))
        tokens = [part.strip() for part in raw_parts]
    else:
        text = str(keywords).strip()
        if '"' in text:
            tokens = [m.group(0).strip('"') for m in re.finditer(r'"[^"]*"|\S+', text)]
        else:
            tokens = text.replace(",", "\n").split()
    out: list[str] = []
    for token in tokens:
        phrase = " ".join(token.replace('"', "").split())
        if phrase:
            out.append(phrase)
    return tuple(out)


def keywords_equal(a: Any, b: Any) -> bool:
    """True when two keyword values represent the same channel keywords."""
    return canonical_keywords(a) == canonical_keywords(b)


def find_playlist(playlists: Iterable[dict[str, Any]], title: str) -> dict[str, Any] | None:
    """Case-insensitive exact match on playlist snippet.title."""
    wanted = " ".join(title.split()).casefold()
    for pl in playlists:
        snippet = pl.get("snippet") or {}
        if " ".join(str(snippet.get("title") or "").split()).casefold() == wanted:
            return pl
    return None


def section_exists(
    sections: Iterable[dict[str, Any]],
    want: dict[str, Any],
    playlist_ids: dict[str, str] | None = None,
) -> bool:
    """Whether a channel section matching the desired spec already exists.

    * ``recentUploads`` / ``popularUploads`` match on snippet.type alone.
    * ``singlePlaylist`` / ``multiplePlaylists`` match on the referenced
      playlist IDs (looked up in ``playlist_ids`` by title).
    """
    wtype = str(want.get("type") or "").casefold()
    playlist_ids = playlist_ids or {}
    for sec in sections:
        snippet = sec.get("snippet") or {}
        # The API returns section types in lowercase (recentuploads,
        # singleplaylist, ...) even though insert accepts camelCase.
        if str(snippet.get("type") or "").casefold() != wtype:
            continue
        if wtype in ("singleplaylist", "multipleplaylists"):
            wanted_title = str(want.get("playlist") or "")
            pid = playlist_ids.get(wanted_title)
            existing = set((sec.get("contentDetails") or {}).get("playlists") or [])
            if pid and pid in existing:
                return True
            continue
        return True
    return False


def merge_branding_channel(
    current: dict[str, Any] | None,
    *,
    description: str | None = None,
    keywords: Any = None,
    country: str | None = None,
    default_language: str | None = None,
    unsubscribed_trailer: str | None = None,
) -> dict[str, Any]:
    """Return a copy of brandingSettings.channel with only the desired updates.

    ``channels.update`` overwrites all writable brandingSettings.channel
    properties, so callers must pass the full merged mapping back. ``keywords``
    may be a list/comma string (formatted with :func:`normalize_keywords`).
    """
    out = dict(current or {})
    if description is not None:
        out["description"] = description.strip()
    if keywords is not None:
        out["keywords"] = normalize_keywords(keywords)
    if country is not None:
        out["country"] = country.strip().upper()
    if default_language is not None:
        out["defaultLanguage"] = default_language.strip()
    if unsubscribed_trailer is not None:
        out["unsubscribedTrailer"] = unsubscribed_trailer.strip()
    return out
