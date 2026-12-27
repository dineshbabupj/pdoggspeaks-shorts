"""Build the upload metadata package: title, description, tags, pinned comment.

Composition rules come from the plan + the adopted rubrics:
- Title under 60 chars, main search phrase early, one hook word (curiosity / number / question).
- Description: first 2 lines hook + search phrase, 2-3 line summary, credit + link to
  the full main video, disclosure when an AI voice is used, then 3-5 hashtags.
- Tags: 10-15 tags, under 500 chars in total, specific names/teams/series/keywords.
"""
from __future__ import annotations

import re
from typing import Any

from . import terms
from .config import channel_sources
from .scoring import (
    DESKTOP_LIMIT,
    choose_best_title,
    tags_char_count,
    title_fallback,
    title_lint,
)
from .util import strip_html_like, truncate_at_word

MAX_DESC_BYTES = 5000
MAX_TAGS_CHARS = 500
MIN_TAGS, MAX_TAGS = 10, 15
MAX_HASHTAGS, MIN_HASHTAGS = 5, 3

DISCLOSURE_DEFAULT = "AI voice was used for the opening hook in this Short."


def _source_placeholders(channel: dict, main_info: dict[str, Any]) -> dict[str, str]:
    """Resolve {handle}/{channel_id}/{url} for the source that owns this video."""
    sources = [s for s in channel_sources(channel) if isinstance(s, dict)]
    cid = str((main_info or {}).get("channel_id") or "").strip()
    chosen: dict[str, Any] = {}
    if cid:
        for src in sources:
            if str(src.get("channel_id") or "").strip() == cid:
                chosen = src
                break
    if not chosen and sources:
        chosen = sources[0]
    channel_id = str(chosen.get("channel_id") or "")
    return {
        "handle": str(chosen.get("handle") or ""),
        "channel_id": channel_id,
        "url": str(chosen.get("url") or (f"https://www.youtube.com/channel/{channel_id}" if channel_id else "")),
    }


def _clean_hashtag(h: str) -> str:
    h = re.sub(r"[^\w#]", "", str(h or "").strip(), flags=re.UNICODE)
    if not h:
        return ""
    return h if h.startswith("#") else "#" + h


def normalize_hashtags(raw: Any, base: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for h in list(raw or []) + list(base or []) + ["#shorts"]:
        c = _clean_hashtag(h)
        key = c.lower()
        if c and key not in seen:
            seen.add(key)
            out.append(c)
    return out[:MAX_HASHTAGS]


DEFAULT_GENERIC_TAGS = [
    "shorts", "youtube shorts", "cricket analysis", "match review", "highlight",
    "sports", "sports shorts", "viral shorts",
]


def normalize_tags(
    raw: Any,
    search_phrase: str,
    fallbacks: list[str],
    generics: list[str] | None = None,
) -> list[str]:
    """Normalise tags; ``generics`` lets a channel supply its own filler tags.

    When ``generics`` is omitted the historical cricket/sports filler list is
    kept so existing channels (Pdoggspeaks) produce identical tags.
    """
    out: list[str] = []
    seen: set[str] = set()

    def add(tag: Any) -> None:
        t = strip_html_like(str(tag or "")).replace(",", " ").strip().lstrip("#").strip()
        t = re.sub(r"\s+", " ", t)
        if not t or len(t) > 60:
            return
        key = t.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(t)

    for t in raw or []:
        add(t)
    out = out[:MAX_TAGS]
    # Fill missing tags from grounded candidates
    for fb in [search_phrase, *search_phrase.split(), *fallbacks]:
        if len(out) >= MIN_TAGS:
            break
        if fb and len(str(fb).strip()) >= 2:
            add(fb)
    filler = list(generics) if generics else DEFAULT_GENERIC_TAGS
    for generic in filler:
        if len(out) >= MIN_TAGS:
            break
        add(generic)
    # Enforce total character limit (keep the most specific tags first)
    while len(out) > MIN_TAGS and tags_char_count(out) > MAX_TAGS_CHARS:
        out.pop()
    return out[:MAX_TAGS]


def compose_description(
    first_lines: list[str],
    summary: str,
    main_url: str,
    credit: str,
    hashtags: list[str],
    disclosure: str = "",
) -> str:
    lines: list[str] = []
    fl = [strip_html_like(x).strip() for x in (first_lines or []) if str(x or "").strip()]
    if fl:
        lines.append("\n".join(fl[:2]))
    if summary and summary.strip():
        lines.append("")
        lines.append(strip_html_like(summary).strip())
    lines.append("")
    lines.append(f"▶ Watch the full video: {main_url}")
    if credit:
        lines.append(strip_html_like(credit).strip())
    if disclosure:
        lines.append(disclosure)
    if hashtags:
        lines.append("")
        lines.append(" ".join(hashtags))
    desc = "\n".join(lines).strip() + "\n"
    # Keep inside the API byte limit by trimming the summary (never the link / credit / hashtags).
    if len(desc.encode("utf-8")) > MAX_DESC_BYTES:
        summary = strip_html_like(summary or "").strip()
        while summary and len(desc.encode("utf-8")) > MAX_DESC_BYTES:
            summary = truncate_at_word(summary, max(0, len(summary) - max(8, len(summary) // 6)))
            lines2: list[str] = []
            if fl:
                lines2.append("\n".join(fl[:2]))
            if summary:
                lines2.append("")
                lines2.append(summary)
            lines2.append("")
            lines2.append(f"▶ Watch the full video: {main_url}")
            if credit:
                lines2.append(strip_html_like(credit).strip())
            if disclosure:
                lines2.append(disclosure)
            if hashtags:
                lines2.append("")
                lines2.append(" ".join(hashtags))
            desc = "\n".join(lines2).strip() + "\n"
        if len(desc.encode("utf-8")) > MAX_DESC_BYTES:
            desc = desc.encode("utf-8")[:MAX_DESC_BYTES].decode("utf-8", "ignore")
    return desc


def build_metadata(
    raw: dict[str, Any] | None,
    moment: dict[str, Any],
    main_info: dict[str, Any],
    channel: dict,
    main_url: str,
    has_synthetic_voice: bool,
    fallback: bool = False,
    style_name: str | None = None,
) -> dict[str, Any]:
    """Turn the LLM's metadata JSON into a validated upload package."""
    raw = raw or {}
    meta_cfg = channel.get("metadata") or {}
    lang = channel.get("language", "en")
    base_tags = list(meta_cfg.get("hashtags_base") or ["#shorts"])
    hint_phrases = list(meta_cfg.get("search_phrase_hints") or [])
    credit = str(meta_cfg.get("credit") or "")
    handle = str(meta_cfg.get("channel_handle") or "")
    # Multi-source channels can use {handle}/{channel_id}/{url} in credit /
    # channel_handle; they resolve to the source that owns the current video.
    for key, value in _source_placeholders(channel, main_info).items():
        credit = credit.replace("{" + key + "}", value)
        handle = handle.replace("{" + key + "}", value)

    on_screen = str(moment.get("on_screen_hook") or moment.get("hook_text") or "").strip()
    hook = str(moment.get("hook_voice") or moment.get("hook_text") or "").strip()
    quote = str(moment.get("quote") or "").strip()
    main_title = str(main_info.get("title") or "").strip()

    # --- search phrase
    search_phrase = str(raw.get("search_phrase") or "").strip()
    if not search_phrase:
        search_phrase = hint_phrases[0] if hint_phrases else (main_title.split("|")[0].strip()[:48] or on_screen[:48])

    # --- title
    title_options = [str(t).strip() for t in (raw.get("title_options") or []) if str(t or "").strip()]
    if fallback or not title_options:
        short_main = main_title.split("|")[0].strip()
        title_options = [
            f"{on_screen} | {short_main}" if short_main else on_screen,
            f"{hook} | {search_phrase}" if search_phrase else hook,
            f"{search_phrase}: {on_screen}" if search_phrase else on_screen,
        ]
    best_title, reports = choose_best_title(title_options, search_phrase)
    if len(best_title) > DESKTOP_LIMIT:
        best_title = title_fallback(best_title, DESKTOP_LIMIT)
    best_title = strip_html_like(best_title)

    # --- description parts
    fl_raw = raw.get("description_hook") or []
    if isinstance(fl_raw, str):
        fl_raw = [fl_raw]
    first_lines = [strip_html_like(str(x)).strip() for x in fl_raw if str(x or "").strip()][:2]
    if not first_lines:
        first_lines = [on_screen]
        if search_phrase and search_phrase.lower() not in on_screen.lower():
            first_lines.append(f"{search_phrase} explained in 60 seconds.")
    summary = str(raw.get("summary") or "").strip()
    if not summary:
        summary = f"Clip from the full video: {main_title}"
    summary = truncate_at_word(strip_html_like(summary), 320)

    # --- hashtags / tags
    hashtags = normalize_hashtags(raw.get("hashtags"), base_tags + ([f"#{search_phrase.replace(' ', '')}"] if search_phrase and " " in search_phrase else []))
    fallback_tags = [
        search_phrase,
        *[str(h).lstrip("#") for h in hashtags[:3]],
        *[str(t) for t in (main_info.get("tags") or [])[:8]],
        handle.lstrip("@"),
        lang,
    ]
    tag_fallbacks = list(meta_cfg.get("tag_fallbacks") or [])
    tags = normalize_tags(raw.get("tags"), search_phrase, fallback_tags, generics=tag_fallbacks or None)

    disclose_cfg = bool((channel.get("policy") or {}).get("disclose_synthetic_voice", True))
    disclosure = ""
    if has_synthetic_voice and disclose_cfg:
        disclosure = str((channel.get("policy") or {}).get("disclosure_text") or DISCLOSURE_DEFAULT)

    description = compose_description(first_lines, summary, main_url, credit, hashtags, disclosure)

    comment_bait = str(raw.get("comment_bait") or "").strip()
    pinned_comment = (f"{comment_bait}\n\n▶ Full video: {main_url}" if comment_bait else f"▶ Full video: {main_url}").strip()

    meta = {
        "title": best_title,
        "title_options": title_options,
        "title_report": reports,
        "description": description,
        "tags": tags,
        "tag_chars": tags_char_count(tags),
        "hashtags": hashtags,
        "search_phrase": search_phrase,
        "comment_bait": comment_bait,
        "pinned_comment": pinned_comment,
        "main_url": main_url,
        "has_synthetic_voice": bool(has_synthetic_voice),
        "synthetic_disclosure": disclosure,
        "language": lang,
        "source_title": main_title,
        "fallback": bool(fallback),
        "on_screen_hook": on_screen,
        "spoken_hook": hook,
    }
    glossary = terms.load_glossary(channel)
    meta["issues"] = validate_metadata(meta, glossary=glossary, language=lang, style_name=style_name)
    return meta


def validate_metadata(
    meta: dict[str, Any],
    glossary: dict[str, Any] | None = None,
    language: str | None = None,
    style_name: str | None = None,
) -> list[str]:
    issues: list[str] = []
    title = meta.get("title", "")
    if not title:
        issues.append("title is empty")
    if len(title) > DESKTOP_LIMIT:
        issues.append(f"title is {len(title)} chars (limit {DESKTOP_LIMIT})")
    if "<" in title or ">" in title:
        issues.append("title contains < or >")
    desc = meta.get("description", "")
    if len(desc.encode("utf-8")) > MAX_DESC_BYTES:
        issues.append("description exceeds 5000 bytes")
    if meta.get("main_url") and meta["main_url"] not in desc:
        issues.append("description does not link the full main video")
    tags = meta.get("tags", [])
    if not (MIN_TAGS <= len(tags) <= MAX_TAGS):
        issues.append(f"tags count is {len(tags)} (want {MIN_TAGS}-{MAX_TAGS})")
    if tags_char_count(tags) > MAX_TAGS_CHARS:
        issues.append(f"tags use {tags_char_count(tags)} chars (limit {MAX_TAGS_CHARS})")
    hs = meta.get("hashtags", [])
    if not (MIN_HASHTAGS <= len(hs) <= MAX_HASHTAGS):
        issues.append(f"hashtag count is {len(hs)} (want {MIN_HASHTAGS}-{MAX_HASHTAGS})")
    if any(not str(h).startswith("#") for h in hs):
        issues.append("hashtags must start with #")

    # --- name glossary, Tamil/English Unicode & script checks (all upload text)
    lang = str(language or meta.get("language") or "en")
    gloss = glossary if isinstance(glossary, dict) else {"names": []}
    fields: dict[str, Any] = {
        "title": title,
        "description": desc,
        "search_phrase": meta.get("search_phrase", ""),
        "comment_bait": meta.get("comment_bait", ""),
        "pinned_comment": meta.get("pinned_comment", ""),
        "tags": ", ".join(str(t) for t in tags if str(t or "").strip()),
        "hashtags": " ".join(str(h) for h in hs if str(h or "").strip()),
    }
    if meta.get("on_screen_hook"):
        fields["on-screen hook"] = str(meta.get("on_screen_hook"))
    if meta.get("spoken_hook"):
        fields["spoken hook"] = str(meta.get("spoken_hook"))
    for i, opt in enumerate(meta.get("title_options") or []):
        if isinstance(opt, str) and opt.strip():
            fields[f"title option {i + 1}"] = opt
    issues.extend(terms.validate_fields(fields, gloss, lang))
    if style_name and meta.get("on_screen_hook"):
        for msg in terms.caption_size_issues(str(meta.get("on_screen_hook")), style_name):
            issues.append(f"on-screen hook: {msg}")
    return issues


def metadata_for_dashboard(meta: dict[str, Any]) -> dict[str, Any]:
    """Compact metadata stored in the clips.meta_json column."""
    keys = (
        "title", "description", "tags", "hashtags", "search_phrase", "comment_bait",
        "pinned_comment", "main_url", "has_synthetic_voice", "synthetic_disclosure",
        "source_title", "issues", "fallback", "title_report",
    )
    return {k: meta.get(k) for k in keys}
