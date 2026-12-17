"""LLM analysis: moment finder, hook writer and metadata writer.

Prompt logic adopts, with credit, the rubrics of the MIT-licensed skills listed
in README.md:
- Jakeschincariol/youtube-agent-skill  (/yt-shorts moment rules, /yt-script hook
  scoring, /yt-seo + /yt-package title/description/tag rules)
- RajkumarDake/clipwise               (0-3 scoring rubric per candidate)
- social-media-skills/youtube-skill   (search phrase first, 3-5 hashtags, limits)
"""
from __future__ import annotations

import json
import logging
from typing import Any

from . import hookscore
from .scoring import (
    has_number,
    is_near_duplicate,
    numbers_grounded,
    quote_dedupe_hash,
    score_moment,
)
from .transcript import Transcript
from .util import clamp, fmt_time, normalize_text

log = logging.getLogger("shorts_auto.analyse")

LANG_NAMES = {
    "en": "English",
    "ta": "Tamil (தமிழ்)",
    "hi": "Hindi (हिन्दी)",
    "te": "Telugu",
    "ml": "Malayalam",
    "kn": "Kannada",
    "bn": "Bengali",
    "mr": "Marathi",
}

# ---------------------------------------------------------------------------
# Shared prompt blocks (rubrics)
# ---------------------------------------------------------------------------
MOMENT_RUBRIC = """You are a senior short-form editor for "{display}", a YouTube Shorts channel that turns the owner's own long-form videos into original Shorts.

TASK: Read the timestamped transcript of one long video and return the best {max_candidates} candidate moments (8-12 if the video has them) as strict JSON.

A Short is NOT "the best moment" - it is a moment that survives WITHOUT the video around it. Pick spans of 20-55 seconds where ALL of these are true:
1. It opens on a complete thought. If the first sentence needs the previous minute, it is not a Short.
2. There is a turn inside it - a claim, then something that complicates, proves or pays it off.
3. It ends on a line (verdict / twist / number / strong statement), not a trail-off.
4. It starts on value or a claim - no intro, no slow setup, no "hello everyone".
5. It is self-contained: makes sense with zero context from the rest of the video.

Score every candidate 0-3 on each key (be strict; 3 is exceptional):
- hook: pattern interrupt / unexpected claim in the first 2 seconds (a number, a bold statement, a confession)
- emotion: real surprise, anger, humour, inspiration, fear or excitement is audible
- curiosity: opens a question early and pays it off at the end (curiosity gap)
- story: mini arc (hook -> problem -> struggle -> twist -> solution -> ending)
- value: teaches something new in under 30 seconds; someone would save it
- relatable: a "this is literally me" moment for the people who watch this channel
Also boost: conflict (X vs Y, myth vs truth, beginner vs expert) and concrete detail (a number, a name, a price, a player).
Drop anything with hook < 2 or that needs context, even if that leaves fewer candidates than asked. Never pad the list.

Do NOT pick two moments that make the same point (including the already-used moments listed below). Use the timestamps to set start/end tightly.

Never invent a number, result, quote or source. Everything in a hook must be supported by the quote itself.
{existing_block}
{channel_block}
LANGUAGE: {language_name}. Hooks, on-screen text and "why" must be written in {language_name} (you may keep English cricket terms that fans actually say, as the speaker does). Quotes stay verbatim from the transcript.

Return ONLY this JSON shape:
{{
  "moments": [
    {{
      "start": 123.4,
      "end": 171.0,
      "first_line": "the first ~12 words of the moment",
      "quote": "the exact words of the moment as spoken",
      "hook": "a NEW first line (<= 16 words) that opens the Short with zero context, same language",
      "on_screen_hook": "different words for the first 2 seconds (<= 9 words)",
      "hook_alt": "one alternative spoken hook",
      "on_screen_hook_alt": "one alternative on-screen hook",
      "why": "one line: why this stops the scroll and why people watch to the end",
      "category": "stat | prediction | opinion | story | explainer | conflict",
      "conflict": false,
      "dedupe_key": "3-6 word core claim of this moment",
      "payoff_start": 166.8,
      "scores": {{"hook": 3, "emotion": 2, "curiosity": 3, "story": 2, "value": 3, "relatable": 2}}
    }}
  ]
}}"""


def _language_name(language: str) -> str:
    return LANG_NAMES.get(str(language).split("-")[0], str(language))


def build_moment_messages(
    transcript: Transcript,
    video_meta: dict[str, Any],
    channel: dict,
    max_candidates: int,
    existing_quotes: list[str] | None = None,
    max_duration: int = 60,
) -> list[dict[str, str]]:
    existing_quotes = existing_quotes or []
    existing_block = ""
    if existing_quotes:
        lines = "\n".join(f"- {q[:180]}" for q in existing_quotes[-25:])
        existing_block = f"\nALREADY USED on this channel (do not repeat these points):\n{lines}\n"
    prompts_cfg = channel.get("prompts") or {}
    channel_block = ""
    if prompts_cfg.get("extra_instructions"):
        channel_block += f"\nCHANNEL NOTES: {prompts_cfg['extra_instructions'].strip()}\n"
    if prompts_cfg.get("forbidden_claims"):
        channel_block += f"NEVER: {prompts_cfg['forbidden_claims'].strip()}\n"
    if prompts_cfg.get("voice_profile"):
        channel_block += f"VOICE: {prompts_cfg['voice_profile'].strip()}\n"
    video_title = str(video_meta.get("title") or "")
    video_desc = str(video_meta.get("description") or "")[:800]
    system = MOMENT_RUBRIC.format(
        display=channel.get("display_name") or channel["name"],
        max_candidates=max_candidates,
        existing_block=existing_block,
        channel_block=channel_block,
        language_name=_language_name(channel.get("language", "en")),
    )
    user = (
        f"MAIN VIDEO TITLE: {video_title}\n"
        f"MAIN VIDEO DESCRIPTION (first 800 chars): {video_desc}\n"
        f"VIDEO DURATION: {fmt_time(transcript.duration)}\n"
        f"SPAN LIMIT: every moment must be at most {max_duration} seconds.\n\n"
        f"TRANSCRIPT (timestamps are [mm:ss.s]):\n{transcript.format_for_prompt()}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _extract_list(raw: Any, key: str) -> list[dict]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        val = raw.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    return []


def _snap_to_words(transcript: Transcript, start: float, end: float, max_duration: float) -> tuple[float, float, str]:
    words = transcript.words
    total = transcript.duration or (words[-1].end if words else 0.0)
    start = clamp(float(start), 0.0, max(0.0, total - 1.0))
    end = clamp(float(end), start + 1.0, total)
    inside = [w for w in words if start <= (w.start + w.end) / 2 <= end]
    if inside:
        new_start = max(0.0, inside[0].start - 0.12)
        new_end = min(total, inside[-1].end + 0.25)
        start, end = new_start, new_end
    if end - start > max_duration:
        end = start + max_duration
    return round(start, 3), round(end, 3), transcript.text_between(start, end)


def normalise_moments(
    raw_list: list[dict],
    transcript: Transcript,
    max_duration: float = 60.0,
    min_duration: float = 10.0,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    total = transcript.duration or (transcript.words[-1].end if transcript.words else 0.0)
    for raw in raw_list:
        try:
            start = float(raw.get("start"))
            end = float(raw.get("end"))
        except (TypeError, ValueError):
            continue
        if total and start > total:
            continue
        start, end, quote = _snap_to_words(transcript, start, end, max_duration)
        dur = end - start
        if not quote.strip() or dur < min_duration or dur > max_duration + 0.01:
            continue
        first_line = str(raw.get("first_line") or "").strip() or " ".join(quote.split()[:12])
        hook = str(raw.get("hook") or "").strip() or first_line
        on_screen = str(raw.get("on_screen_hook") or "").strip() or hook
        category = str(raw.get("category") or "opinion").strip().lower()
        if category not in ("stat", "prediction", "opinion", "story", "explainer", "conflict"):
            category = "opinion"
        conflict = bool(raw.get("conflict")) or category == "conflict"
        hs = hookscore.score(hook)
        sc = score_moment(raw.get("scores"), hook_verdict=hs["verdict"], conflict=conflict)
        dedupe_key = str(raw.get("dedupe_key") or "").strip() or " ".join(quote.split()[:6])
        payoff = raw.get("payoff_start")
        try:
            payoff_start = clamp(float(payoff), start, end) if payoff is not None else None
        except (TypeError, ValueError):
            payoff_start = None
        out.append(
            {
                "start": start,
                "end": end,
                "duration": round(dur, 2),
                "quote": quote,
                "first_line": first_line,
                "hook": hook,
                "on_screen_hook": on_screen,
                "hook_alt": str(raw.get("hook_alt") or "").strip(),
                "on_screen_hook_alt": str(raw.get("on_screen_hook_alt") or "").strip(),
                "why": str(raw.get("why") or "").strip(),
                "category": category,
                "conflict": conflict,
                "dedupe_key": dedupe_key,
                "payoff_start": payoff_start,
                "scores": sc["scores"],
                "rubric_total": sc["rubric_total"],
                "hook_ok": sc["hook_ok"],
                "hook_verdict": hs["verdict"],
                "hook_formula": hs["formula"],
                "score": sc["total"],
            }
        )
    out.sort(key=lambda m: -m["score"])
    return out


def select_moments(
    moments: list[dict[str, Any]],
    existing_quotes: list[str] | None = None,
    limit: int = 2,
    threshold: float = 0.55,
) -> list[dict[str, Any]]:
    """Pick the best non-duplicate, hook-eligible moments."""
    existing = list(existing_quotes or [])
    seen_keys: list[str] = []
    picked: list[dict[str, Any]] = []
    for m in sorted(moments, key=lambda x: -x["score"]):
        if len(picked) >= limit:
            break
        if not m.get("hook_ok", True):
            continue
        if is_near_duplicate(m["quote"], existing, threshold):
            continue
        key = str(m.get("dedupe_key") or "").strip()
        if key and (is_near_duplicate(key, seen_keys, 0.8) or is_near_duplicate(key, existing, 0.8)):
            continue
        picked.append(m)
        existing.append(m["quote"])
        if key:
            seen_keys.append(key)
    return picked


def find_moments(
    llm: Any,
    transcript: Transcript,
    video_meta: dict[str, Any],
    channel: dict,
    max_candidates: int = 12,
    existing_quotes: list[str] | None = None,
    max_duration: float = 60.0,
    min_duration: float = 10.0,
) -> list[dict[str, Any]]:
    messages = build_moment_messages(transcript, video_meta, channel, max_candidates, existing_quotes, int(max_duration))
    raw = llm.chat_json(messages)
    items = _extract_list(raw, "moments")
    moments = normalise_moments(items, transcript, max_duration=max_duration, min_duration=min_duration)
    log.info("LLM returned %s raw moments, %s valid after normalisation", len(items), len(moments))
    return moments


# ---------------------------------------------------------------------------
# Hook / commentary pack
# ---------------------------------------------------------------------------
HOOK_SYSTEM = """You write scroll-stopping first lines for Shorts cut from the owner's own long-form video.

For the clip below, write in {language_name}:
1. "spoken_hooks": 5 NEW first lines (each 9-24 words) that could open the Short with ZERO context. Use different hook formulas (statistic, mistake, contrarian flip, reveal, direct question, warning, named result...). Confirm the title promise immediately, one idea per hook, specific names/numbers only if they appear in the clip or main video title.
2. "on_screen_hooks": 5 short text overlays for the first 2 seconds (<= 9 words). DIFFERENT words from the spoken hook - the screen should say what the voice does not. Big, concrete, readable.
3. "stat_line": one short line (<= 12 words) built around a real number that is actually said in the clip, or "" if the clip has no number. Never invent a figure.
4. "question_hook": one question (<= 10 words) that the clip answers, or "" if none fits. It must end with "?".
5. "commentary": a 2-sentence voiceover intro (<= 30 words) telling viewers why this clip matters and what they will learn - no clickbait, no invented facts.
6. "comment_bait": one short question that invites replies (<= 12 words), grounded in the topic.

HARD RULES:
- Never invent a number, result, quote or source. Numbers in hooks must appear in the clip quote or main video title.
- Stay in the speaker's language and voice.
- No "welcome back", no channel name, no "subscribe", no "in this video".
{extra}
Return ONLY JSON with keys: spoken_hooks, on_screen_hooks, stat_line, question_hook, commentary, comment_bait."""


def build_hook_messages(moment: dict[str, Any], transcript: Transcript, channel: dict, video_meta: dict[str, Any]) -> list[dict[str, str]]:
    prompts_cfg = channel.get("prompts") or {}
    extra = ""
    if prompts_cfg.get("extra_instructions"):
        extra += f"\nCHANNEL NOTES: {prompts_cfg['extra_instructions'].strip()}\n"
    if prompts_cfg.get("voice_profile"):
        extra += f"VOICE: {prompts_cfg['voice_profile'].strip()}\n"
    if prompts_cfg.get("forbidden_claims"):
        extra += f"NEVER: {prompts_cfg['forbidden_claims'].strip()}\n"
    system = HOOK_SYSTEM.format(language_name=_language_name(channel.get("language", "en")), extra=extra)
    user = (
        f"MAIN VIDEO TITLE: {video_meta.get('title', '')}\n"
        f"CLIP TIME: {fmt_time(moment['start'])} - {fmt_time(moment['end'])}\n"
        f"CLIP QUOTE (verbatim):\n{moment['quote']}\n\n"
        f"DRAFT HOOKS FROM THE MOMENT FINDER: spoken={moment.get('hook', '')!r}, on-screen={moment.get('on_screen_hook', '')!r}\n"
        f"WHY IT WORKS: {moment.get('why', '')}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _ensure_question(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return ""
    if not t.endswith("?"):
        t = t.rstrip(" .!।") + "?"
    return t


def _first_sentence_with_number(text: str, max_words: int = 14) -> str:
    parts = [p.strip() for p in text.replace("?", ".").replace("!", ".").split(".") if p.strip()]
    for p in parts:
        if has_number(p) and len(hookscore.words(p)) <= max_words + 4:
            return p + ("?" if text.strip().endswith("?") and p == parts[-1] else "")
    for p in parts:
        if has_number(p):
            ws = p.split()
            return " ".join(ws[:max_words])
    return ""


def hook_pack_from_raw(raw: dict[str, Any] | None, moment: dict[str, Any], source_text: str) -> dict[str, Any]:
    """Pick the best grounded hooks with the hook panel (deterministic, testable)."""
    raw = raw or {}
    lang = "x"

    def grounded(text: str) -> bool:
        return bool(text and text.strip()) and numbers_grounded(text, source_text)

    # The dedicated hook writer's candidates are preferred; the moment finder's drafts are fallbacks.
    spoken_raw = [str(x).strip() for x in (raw.get("spoken_hooks") or []) if grounded(str(x))]
    spoken_fallback = [str(x).strip() for x in (moment.get("hook", ""), moment.get("hook_alt", ""), moment.get("first_line", "")) if grounded(str(x))]
    spoken_cands = spoken_raw or spoken_fallback
    spoken_ranked = hookscore.rank(spoken_cands)
    spoken = spoken_ranked[0]["hook"] if spoken_ranked else (moment.get("hook") or moment.get("first_line") or "")
    spoken_verdict = spoken_ranked[0]["verdict"] if spoken_ranked else 0

    on_raw = [str(x).strip() for x in (raw.get("on_screen_hooks") or []) if grounded(str(x))]
    on_fallback = [str(x).strip() for x in (moment.get("on_screen_hook", ""), moment.get("on_screen_hook_alt", "")) if grounded(str(x))]
    on_cands = on_raw or on_fallback
    # Prefer on-screen hooks that differ from the spoken line and are short.
    filtered = [s for s in on_cands if normalize_text(s) != normalize_text(spoken)]
    if not filtered:
        filtered = on_cands or [spoken]
    short = [s for s in filtered if len(hookscore.words(s)) <= 10] or filtered
    on_ranked = hookscore.rank(short)
    on_screen = on_ranked[0]["hook"] if on_ranked else spoken

    stat_raw = str(raw.get("stat_line") or "").strip()
    if not (stat_raw and has_number(stat_raw) and numbers_grounded(stat_raw, source_text)):
        stat_raw = _first_sentence_with_number(moment.get("quote", ""))
    if stat_raw:
        stat_raw = " ".join(stat_raw.split()[:14])

    q_raw = _ensure_question(str(raw.get("question_hook") or ""))
    if q_raw and not numbers_grounded(q_raw, source_text):
        q_raw = ""
    if not q_raw:
        for cand in (moment.get("on_screen_hook", ""), moment.get("hook", "")):
            if str(cand).strip().endswith("?"):
                q_raw = str(cand).strip()
                break

    commentary = str(raw.get("commentary") or "").strip()
    if commentary and not numbers_grounded(commentary, source_text):
        commentary = ""
    if not commentary:
        first_sent = moment.get("quote", "").split(".")[0].strip()
        commentary = f"{on_screen}. {first_sent[:140]}".strip()

    comment_bait = str(raw.get("comment_bait") or "").strip()
    return {
        "spoken_hook": spoken,
        "on_screen_hook": on_screen,
        "spoken_verdict": spoken_verdict,
        "spoken_report": spoken_ranked[:3],
        "on_screen_report": on_ranked[:3],
        "stat_line": stat_raw,
        "question_hook": q_raw,
        "commentary": commentary,
        "comment_bait": comment_bait,
    }


def write_hook_pack(
    llm: Any,
    moment: dict[str, Any],
    transcript: Transcript,
    channel: dict,
    video_meta: dict[str, Any],
) -> dict[str, Any]:
    messages = build_hook_messages(moment, transcript, channel, video_meta)
    raw = llm.chat_json(messages)
    if not isinstance(raw, dict):
        raw = {}
    source_text = f"{moment.get('quote', '')} {video_meta.get('title', '')}"
    return hook_pack_from_raw(raw, moment, source_text)


# ---------------------------------------------------------------------------
# Metadata pack
# ---------------------------------------------------------------------------
METADATA_SYSTEM = """You are the SEO and packaging writer for "{display}", a YouTube Shorts channel. Write the upload metadata for ONE Short, from the clip and the main video's real title/description/tags.

STEP 1 - SEARCH PHRASE: decide the search phrase a real person would type on YouTube to find this clip (e.g. "IND vs SL 2nd ODI review", "Rohit Sharma century analysis"). Use the channel's search hints when they fit: {hints}. Use names, teams, series and numbers from the title + transcript. Never generic words like "cricket video".

STEP 2 - TITLES: write 3 title options. Rules:
- Under 60 characters (strive for <= 60; mobile cuts near 40, so keep the subject early).
- Put the main search phrase early in the title.
- Include ONE hook element: a number, a question, curiosity or a strong claim that the clip actually pays off (no misleading clickbait).
- At most 2 ALL-CAPS words. No < or >. No vague adjectives (amazing, insane, ultimate, shocking...).
- Example shapes: "<Search phrase>: <number/claim twist>", "<Bold claim> | <Search phrase>", "<Question about the search phrase>?"

STEP 3 - DESCRIPTION:
- "description_hook": first two lines (each <= 90 chars). Together they are the search snippet: line 1 must contain the search phrase and give a reason to watch; line 2 adds the hook/stakes.
- "summary": 2-3 short lines summarising what happens in the clip (grounded in the quote).

STEP 4 - TAGS: 10-15 tags, total under 500 characters (commas and quotes count). Use specific player names, teams, series, tournament names, the search phrase and its spelling variants, plus a few language/format tags. No unrelated stuffing.

STEP 5 - HASHTAGS: 3-5 hashtags (each starts with #) related to the clip; always include #shorts.

STEP 6 - "comment_bait": one line question inviting replies, grounded in the clip.

LANGUAGE: Write title, description and comment_bait in {language_name}. Keep names/terms in English where people actually search in English. Tags can mix {language_name} and English keywords.

Never invent a number, result, quote or source. Everything must be supported by the clip or the main video metadata.
{extra}
Return ONLY this JSON:
{{
  "search_phrase": "...",
  "title_options": ["...", "...", "..."],
  "description_hook": ["line 1", "line 2"],
  "summary": "...",
  "tags": ["...", "... (10-15)"],
  "hashtags": ["#shorts", "..."],
  "comment_bait": "..."
}}"""


def build_metadata_messages(
    moment: dict[str, Any],
    hook_pack: dict[str, Any],
    transcript: Transcript,
    video_meta: dict[str, Any],
    channel: dict,
    format_name: str,
) -> list[dict[str, str]]:
    prompts_cfg = channel.get("prompts") or {}
    meta_cfg = channel.get("metadata") or {}
    hints = ", ".join(str(h) for h in (meta_cfg.get("search_phrase_hints") or [])) or "(none given)"
    extra = ""
    if prompts_cfg.get("extra_instructions"):
        extra += f"\nCHANNEL NOTES: {prompts_cfg['extra_instructions'].strip()}\n"
    if prompts_cfg.get("voice_profile"):
        extra += f"VOICE: {prompts_cfg['voice_profile'].strip()}\n"
    system = METADATA_SYSTEM.format(
        display=channel.get("display_name") or channel["name"],
        hints=hints,
        language_name=_language_name(channel.get("language", "en")),
        extra=extra,
    )
    tags = ", ".join(str(t) for t in (video_meta.get("tags") or [])[:20])
    # Transcript context around the clip: a little before and after for grounding.
    ctx = transcript.format_for_prompt()
    user = (
        f"MAIN VIDEO TITLE: {video_meta.get('title', '')}\n"
        f"MAIN VIDEO DESCRIPTION (first 1200 chars): {str(video_meta.get('description', ''))[:1200]}\n"
        f"MAIN VIDEO TAGS: {tags}\n"
        f"MAIN VIDEO URL: {video_meta.get('webpage_url') or ('https://www.youtube.com/watch?v=' + str(video_meta.get('video_id', '')))}\n\n"
        f"CLIP ({fmt_time(moment['start'])} - {fmt_time(moment['end'])}, format: {format_name}):\n"
        f"QUOTE: {moment['quote']}\n"
        f"SPOKEN HOOK: {hook_pack.get('spoken_hook', '')}\n"
        f"ON-SCREEN HOOK: {hook_pack.get('on_screen_hook', '')}\n"
        f"WHY IT WORKS: {moment.get('why', '')}\n"
        f"CATEGORY: {moment.get('category', '')}\n"
    )
    if len(ctx) <= 35000:
        user += f"\nFULL TRANSCRIPT (for names/context):\n{ctx}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def write_metadata_raw(
    llm: Any,
    moment: dict[str, Any],
    hook_pack: dict[str, Any],
    transcript: Transcript,
    video_meta: dict[str, Any],
    channel: dict,
    format_name: str,
) -> dict[str, Any]:
    messages = build_metadata_messages(moment, hook_pack, transcript, video_meta, channel, format_name)
    raw = llm.chat_json(messages)
    return raw if isinstance(raw, dict) else {}
