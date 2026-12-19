"""LLM analysis: moment finder, hook writer and metadata writer.

Prompt logic adopts, with credit, the rubrics/ideas of the MIT-licensed open
source skills listed in README.md and THIRD_PARTY_NOTICES.md:

- Jakeschincariol/youtube-agent-skill: /yt-shorts self-contained moment rules,
  /yt-script hook scoring panel, /yt-edit dead-air cue, /yt-package title rules.
- RajkumarDake/clipwise: 0-3 scoring rubric per candidate.
- social-media-skills/youtube-skill: search phrase first, 3-5 hashtags, limits.
- op7418/Youtube-clipper-skill (part 2 idea only): cut on topic / sentence
  boundaries, never at arbitrary timestamps.
- AgriciDaniel/claude-youtube: shorts-playbook (loop setup, visual change
  markers, hook types), seo-playbook and metadata.md title/description/tags.

Moment selection is strict: the LLM's ``quote`` must be an exact verbatim
substring of the full timestamped transcript and must line up with its word
timecodes; cuts are snapped only to complete-sentence boundaries, never to
arbitrary seconds. Clips are 30-60 seconds by default.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from . import hookscore, terms
from . import styles as styles_mod
from .scoring import (
    has_number,
    is_near_duplicate,
    numbers_grounded,
    quote_dedupe_hash,
    score_moment,
)
from .transcript import Transcript
import unicodedata

from .util import clamp, fmt_time, normalize_text as fold_text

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

# Spoken moments: cut on complete sentences with a small breath pad (never mid-word).
SPAN_LEAD_PAD = 0.12
SPAN_TAIL_PAD = 0.25
# LLM start/end must line up with the quote's first/last word timecodes.
QUOTE_TIME_TOLERANCE = 1.25
# Spoken hooks below the upstream panel's WORKABLE band are rejected.
HOOK_MIN_VERDICT = hookscore.WORKABLE  # 55

# ---------------------------------------------------------------------------
# Shared prompt blocks (rubrics)
# ---------------------------------------------------------------------------
MOMENT_RUBRIC = """You are a senior short-form editor for "{display}", a YouTube Shorts channel that turns the owner's own long-form videos into original Shorts.

TASK: Read the FULL timestamped transcript of one long video and return the best {max_candidates} candidate moments (8-12 if the video has them) as strict JSON.

A Short is NOT "the best moment" - it is a moment that survives WITHOUT the video around it. Pick spans of {min_duration}-{max_duration} seconds (every moment must be at least {min_duration} and at most {max_duration} seconds) where ALL of these are true:
1. It opens on a complete thought at a sentence/topic boundary. If the first sentence needs the previous minute, it is not a Short.
2. There is a turn inside it - a claim, then something that complicates, proves or pays it off.
3. It ends on a complete sentence (a verdict / twist / number / strong statement), not a trail-off and not mid-sentence.
4. It starts on value or a claim - no intro, no slow setup, no "hello everyone".
5. It is self-contained: makes sense with zero context from the rest of the video.
6. It has a loop point: the last line sets up the first line so the Short can loop cleanly.
7. There is something for the eye: a visual change marker (a number, a name, a contrast, a list) in the first two seconds.

CUT RULES (HARD - a candidate that breaks any of these is rejected):
- Cuts happen ONLY on complete sentence / topic boundaries (semantic chaptering). Never cut by fixed seconds, loudness, motion or random timestamps.
- NEVER start or end mid-sentence or mid-word. The first quote word must be the first word of a sentence and the last quote word must be the last word of a sentence.
- Do not start on a context-dependent fragment (a sentence beginning with a lowercase continuation word like "but when..." or "like that.").
- "quote" MUST be an exact, verbatim substring of the transcript (copy the words exactly, punctuation included) - no ellipses, no paraphrase, no merged sentences.
- "start" and "end" MUST match the first and last word timecodes of that quote (within ~1 second), and the span must be {min_duration}-{max_duration} seconds.

Score every candidate 0-3 on each key (be strict; 3 is exceptional):
- hook: pattern interrupt / unexpected claim in the first 2 seconds (a number, a bold statement, a confession)
- emotion: real surprise, anger, humour, inspiration, fear or excitement is audible
- curiosity: opens a question early and pays it off at the end (curiosity gap)
- story: mini arc (hook -> problem -> struggle -> twist -> solution -> ending)
- value: teaches something new in the span; someone would save it
- relatable: a "this is literally me" moment for the people who watch this channel
Also boost: conflict (X vs Y, myth vs truth, beginner vs expert) and concrete detail (a number, a name, a price, a player).
Drop anything with hook < 2 or that needs context, even if that leaves fewer candidates than asked. Never pad the list.

Do NOT pick two moments that make the same point (including the already-used moments listed below). Use the transcript timecodes to set start/end tightly to the sentence boundaries.

Never invent a number, result, quote or source. Everything in a hook must be supported by the quote itself.
{existing_block}
{channel_block}
{glossary_block}LANGUAGE: {language_name}. Hooks, on-screen text and "why" must be written in {language_name} (you may keep English cricket terms that fans actually say, as the speaker does). Quotes stay verbatim from the transcript.

Return ONLY this JSON shape:
{{
  "moments": [
    {{
      "start": 123.4,
      "end": 171.0,
      "first_line": "the first ~12 words of the moment",
      "quote": "the exact words of the moment as spoken (verbatim substring of the transcript, complete sentences only)",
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


def _glossary_for(channel: dict, glossary: dict[str, Any] | None = None) -> dict[str, Any]:
    if isinstance(glossary, dict) and glossary.get("names") is not None:
        return glossary
    try:
        return terms.load_glossary(channel)
    except Exception:
        return {"names": []}


def build_moment_messages(
    transcript: Transcript,
    video_meta: dict[str, Any],
    channel: dict,
    max_candidates: int,
    existing_quotes: list[str] | None = None,
    max_duration: int = 60,
    min_duration: int = 30,
    glossary: dict[str, Any] | None = None,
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
    gloss = _glossary_for(channel, glossary)
    video_title = str(video_meta.get("title") or "")
    video_desc = str(video_meta.get("description") or "")[:800]
    system = MOMENT_RUBRIC.format(
        display=channel.get("display_name") or channel["name"],
        max_candidates=max_candidates,
        min_duration=int(min_duration),
        max_duration=int(max_duration),
        existing_block=existing_block,
        channel_block=channel_block,
        glossary_block=terms.glossary_prompt_block(gloss),
        language_name=_language_name(channel.get("language", "en")),
    )
    user = (
        f"MAIN VIDEO TITLE: {video_title}\n"
        f"MAIN VIDEO DESCRIPTION (first 800 chars): {video_desc}\n"
        f"VIDEO DURATION: {fmt_time(transcript.duration)}\n"
        f"SPAN LIMIT: every moment must be at most {int(max_duration)} seconds and at least {int(min_duration)} seconds.\n\n"
        f"FULL TRANSCRIPT (timestamps are [mm:ss.s]):\n{transcript.format_for_prompt()}"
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


def _norm_ws(text: Any) -> str:
    """NFC-normalise and collapse whitespace, preserving exact wording/case/punctuation."""
    return " ".join(unicodedata.normalize("NFC", str(text or "")).split())


def _locate_quote(transcript: Transcript, quote: Any) -> tuple[tuple[int, int] | None, str]:
    """Find the contiguous word span of an exact verbatim quote.

    Returns ``((first_idx, last_idx), "")`` or ``(None, reason)``.
    """
    q = _norm_ws(quote)
    if not q:
        return None, "missing quote"
    flat = _norm_ws(transcript.text)
    if q not in flat:
        return None, "quote is not an exact substring of the transcript"
    qt = q.split()
    words = transcript.words
    wt = [_norm_ws(w.text) for w in words]
    n = len(qt)
    for i in range(0, len(words) - n + 1):
        if wt[i : i + n] == qt:
            return (i, i + n - 1), ""
    return None, "quote does not match transcript word timecodes"


def _validate_moment_span(
    transcript: Transcript,
    decl_start: float,
    decl_end: float,
    quote: Any,
    max_duration: float,
    min_duration: float,
) -> tuple[dict[str, Any] | None, str]:
    """Validate a raw candidate against the transcript; return derived span or reason."""
    words = transcript.words
    if not words:
        return None, "transcript has no usable words"
    span, why = _locate_quote(transcript, quote)
    if span is None:
        return None, why
    i, j = span
    sents = transcript.sentences()
    first_map = {s.first_word: s for s in sents}
    last_map = {s.last_word: s for s in sents}
    if i not in first_map:
        return None, "quote starts mid-sentence or mid-word"
    if j not in last_map:
        return None, "quote ends mid-sentence or mid-word"
    first_txt = str(words[i].text or "").strip()
    if first_txt and first_txt[0].isalpha() and first_txt[0].islower():
        return None, "quote starts with a context-dependent fragment (not a topic boundary)"
    # Part 2 idea from op7418/Youtube-clipper-skill: never begin on filler-only dead air.
    try:
        from . import skills as skills_mod

        if skills_mod.is_filler_only(first_map[i].text):
            return None, "quote starts on filler-only speech"
    except Exception:
        pass
    q_start = float(words[i].start)
    q_end = float(words[j].end)
    if abs(float(decl_start) - q_start) > QUOTE_TIME_TOLERANCE:
        return None, f"start {float(decl_start):.2f}s does not match quote word timecode {q_start:.2f}s"
    if abs(float(decl_end) - q_end) > QUOTE_TIME_TOLERANCE:
        return None, f"end {float(decl_end):.2f}s does not match quote word timecode {q_end:.2f}s"
    total = transcript.duration or float(words[-1].end)
    start = round(max(0.0, q_start - SPAN_LEAD_PAD), 3)
    end = round(min(total, q_end + SPAN_TAIL_PAD), 3)
    dur = end - start
    if dur < float(min_duration) - 0.01:
        return None, f"too short: {dur:.2f}s < {float(min_duration):.0f}s minimum"
    if dur > float(max_duration) + 0.01:
        return None, f"too long: {dur:.2f}s > {float(max_duration):.0f}s maximum"
    return {
        "start": start,
        "end": end,
        "duration": round(dur, 2),
        "quote": _norm_ws(" ".join(w.text for w in words[i : j + 1])),
        "quote_start": q_start,
        "quote_end": q_end,
        "first_word": i,
        "last_word": j,
        "sentence_start": round(first_map[i].start, 3),
        "sentence_end": round(last_map[j].end, 3),
    }, ""


def normalise_moments(
    raw_list: list[dict],
    transcript: Transcript,
    max_duration: float = 60.0,
    min_duration: float = 30.0,
    rejected: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Validate LLM candidates strictly (exact quote + sentence boundaries + duration)."""
    out: list[dict[str, Any]] = []

    def reject(raw: Any, why: str) -> None:
        if rejected is not None:
            item = raw if isinstance(raw, dict) else {"raw": raw}
            rejected.append({"start": item.get("start"), "end": item.get("end"), "reason": why})

    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        try:
            decl_start = float(raw.get("start"))
            decl_end = float(raw.get("end"))
        except (TypeError, ValueError):
            reject(raw, "invalid start/end")
            continue
        if decl_end <= decl_start:
            reject(raw, "end must be after start")
            continue
        span, why = _validate_moment_span(
            transcript, decl_start, decl_end, raw.get("quote"), max_duration, min_duration
        )
        if span is None:
            reject(raw, why or "invalid candidate")
            continue
        start, end, quote, dur = span["start"], span["end"], span["quote"], span["duration"]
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
                "duration": dur,
                "quote": quote,
                "quote_start": span["quote_start"],
                "quote_end": span["quote_end"],
                "sentence_start": span["sentence_start"],
                "sentence_end": span["sentence_end"],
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
    min_duration: float = 30.0,
    glossary: dict[str, Any] | None = None,
    rejected: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    messages = build_moment_messages(
        transcript, video_meta, channel, max_candidates, existing_quotes,
        int(max_duration), int(min_duration), glossary=glossary,
    )
    raw = llm.chat_json(messages)
    items = _extract_list(raw, "moments")
    rej = rejected if rejected is not None else []
    moments = normalise_moments(items, transcript, max_duration=max_duration, min_duration=min_duration, rejected=rej)
    log.info("LLM returned %s raw moments, %s valid after strict transcript/duration checks", len(items), len(moments))
    for r in rej[:8]:
        log.warning("Rejected candidate %s-%ss: %s", r.get("start"), r.get("end"), r.get("reason"))
    return moments


# ---------------------------------------------------------------------------
# Hook / commentary pack
# ---------------------------------------------------------------------------
HOOK_SYSTEM = """You write scroll-stopping first lines for Shorts cut from the owner's own long-form video.

For the clip below, write in {language_name}:
1. "spoken_hooks": 5 NEW first lines (each 9-24 words) that could open the Short with ZERO context. Use different hook types (statistic, mistake, contrarian flip, reveal, direct question, warning, named result...). Confirm the title promise immediately, one idea per hook, specific names/numbers only if they appear in the clip or main video title. Every spoken hook must score WORKABLE or better (>= 55) on the five-property hook panel: SPECIFICITY (a number/name/date), ADDRESS ("you" in the first six words), STAKES (what it costs them), CURIOSITY (an open loop), BREVITY (9-24 words). A weak link in any one property fails the hook.
2. "on_screen_hooks": 5 short text overlays for the first 2 seconds (DIFFERENT words from the spoken hook - the screen should say what the voice does not; big, concrete, readable; this is the visual change marker for the first two seconds). HARD caption-size limit for this edit style: at most {max_chars} characters AND at most {max_words} words each.
3. "stat_line": one short line (<= 12 words) built around a real number that is actually said in the clip, or "" if the clip has no number. Never invent a figure.
4. "question_hook": one question (<= 10 words) that the clip answers, or "" if none fits. It must end with "?".
5. "commentary": a 2-sentence voiceover intro (<= 30 words) telling viewers why this clip matters and what they will learn - no clickbait, no invented facts.
6. "comment_bait": one short question that invites replies (<= 12 words), grounded in the topic.
7. LOOP SETUP: end the spoken hook so its last words set up a replay of the first line (the Short should loop cleanly).

HARD RULES:
- Never invent a number, result, quote or source. Numbers in hooks must appear in the clip quote or main video title.
- Stay in the speaker's language and voice.
- No "welcome back", no channel name, no "subscribe", no "in this video".
- Use the glossary spellings exactly (Tamil and English).
{glossary_block}{extra}
Return ONLY JSON with keys: spoken_hooks, on_screen_hooks, stat_line, question_hook, commentary, comment_bait."""


def build_hook_messages(
    moment: dict[str, Any],
    transcript: Transcript,
    channel: dict,
    video_meta: dict[str, Any],
    glossary: dict[str, Any] | None = None,
    style_name: str | None = None,
) -> list[dict[str, str]]:
    prompts_cfg = channel.get("prompts") or {}
    extra = ""
    if prompts_cfg.get("extra_instructions"):
        extra += f"\nCHANNEL NOTES: {prompts_cfg['extra_instructions'].strip()}\n"
    if prompts_cfg.get("voice_profile"):
        extra += f"VOICE: {prompts_cfg['voice_profile'].strip()}\n"
    if prompts_cfg.get("forbidden_claims"):
        extra += f"NEVER: {prompts_cfg['forbidden_claims'].strip()}\n"
    gloss = _glossary_for(channel, glossary)
    caption_spec = styles_mod.get_style(style_name).get("caption") or {}
    system = HOOK_SYSTEM.format(
        language_name=_language_name(channel.get("language", "en")),
        glossary_block=terms.glossary_prompt_block(gloss),
        max_chars=int(caption_spec.get("max_chars") or 24),
        max_words=int(caption_spec.get("max_words") or 4),
        extra=extra,
    )
    context = ""
    if transcript is not None and getattr(transcript, "segments", None) is not None:
        context = transcript.format_context(moment.get("start", 0.0), moment.get("end", 0.0), pad=60.0)
    user = (
        f"MAIN VIDEO TITLE: {video_meta.get('title', '')}\n"
        f"CLIP TIME: {fmt_time(moment['start'])} - {fmt_time(moment['end'])} ({float(moment.get('duration', float(moment['end']) - float(moment['start']))):.1f}s)\n"
        f"CLIP QUOTE (verbatim):\n{moment['quote']}\n\n"
        f"DRAFT HOOKS FROM THE MOMENT FINDER: spoken={moment.get('hook', '')!r}, on-screen={moment.get('on_screen_hook', '')!r}\n"
        f"WHY IT WORKS: {moment.get('why', '')}\n\n"
        f"TRANSCRIPT CONTEXT (+/- 60 s around the clip; * marks the clip):\n{context}"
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


def hook_pack_from_raw(
    raw: dict[str, Any] | None,
    moment: dict[str, Any],
    source_text: str,
    style_name: str | None = None,
) -> dict[str, Any]:
    """Pick the best grounded hooks with the hook panel + style caption limits."""
    raw = raw or {}

    def grounded(text: str) -> bool:
        return bool(text and text.strip()) and numbers_grounded(text, source_text)

    # The dedicated hook writer's candidates are preferred; the moment finder's drafts are fallbacks.
    spoken_raw = [str(x).strip() for x in (raw.get("spoken_hooks") or []) if grounded(str(x))]
    spoken_fallback = [str(x).strip() for x in (moment.get("hook", ""), moment.get("hook_alt", ""), moment.get("first_line", "")) if grounded(str(x))]
    spoken_cands = spoken_raw or spoken_fallback
    spoken_ranked = hookscore.rank(spoken_cands)
    spoken = spoken_ranked[0]["hook"] if spoken_ranked else (moment.get("hook") or moment.get("first_line") or "")
    spoken_verdict = spoken_ranked[0]["verdict"] if spoken_ranked else 0
    spoken_band = spoken_ranked[0]["band"] if spoken_ranked else hookscore.band(0)
    spoken_ok = bool(spoken_ranked) and spoken_verdict >= HOOK_MIN_VERDICT

    on_raw = [str(x).strip() for x in (raw.get("on_screen_hooks") or []) if grounded(str(x))]
    on_fallback = [str(x).strip() for x in (moment.get("on_screen_hook", ""), moment.get("on_screen_hook_alt", "")) if grounded(str(x))]
    on_cands = on_raw or on_fallback
    # Prefer on-screen hooks that differ from the spoken line, fit the style's
    # caption size and are short.
    filtered = [s for s in on_cands if fold_text(s) != fold_text(spoken)]
    if not filtered:
        filtered = list(on_cands or [spoken])
    fitting = [s for s in filtered if not terms.caption_size_issues(s, style_name)]
    pool = fitting or [s for s in filtered if len(hookscore.words(s)) <= 10] or filtered
    on_ranked = hookscore.rank(pool)
    on_screen = on_ranked[0]["hook"] if on_ranked else spoken
    on_size_issues = terms.caption_size_issues(on_screen, style_name) if style_name else []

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
        "spoken_band": spoken_band,
        "spoken_ok": spoken_ok,
        "hook_min_verdict": HOOK_MIN_VERDICT,
        "on_screen_ok": not on_size_issues,
        "on_screen_size_issues": on_size_issues,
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
    style_name: str | None = None,
    glossary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    messages = build_hook_messages(moment, transcript, channel, video_meta, glossary=glossary, style_name=style_name)
    raw = llm.chat_json(messages)
    if not isinstance(raw, dict):
        raw = {}
    source_text = f"{moment.get('quote', '')} {video_meta.get('title', '')}"
    return hook_pack_from_raw(raw, moment, source_text, style_name=style_name)


# ---------------------------------------------------------------------------
# Metadata pack
# ---------------------------------------------------------------------------
METADATA_SYSTEM = """You are the SEO and packaging writer for "{display}", a YouTube Shorts channel. Write the upload metadata for ONE Short, from the clip and the main video's real title/description/tags.

STEP 1 - SEARCH PHRASE: decide the search phrase a real person would type on YouTube to find this clip (e.g. "IND vs SL 2nd ODI review", "Rohit Sharma century analysis"). Use the channel's search hints when they fit: {hints}. Use names, teams, series and numbers from the title + transcript. Never generic words like "cricket video".

STEP 2 - TITLES: write 3 title options. Rules:
- Under 60 characters (strive for <= 60; mobile cuts near 40, so keep the subject early).
- Front-load the main search phrase in the first 40-50 characters.
- Include ONE hook element: a number, a question, curiosity or a strong claim that the clip actually pays off (no misleading clickbait).
- At most 2 ALL-CAPS words. No < or >. No vague adjectives (amazing, insane, ultimate, shocking...).
- The title must not repeat the on-screen hook text: title and on-screen text should carry different words.
- Example shapes: "<Search phrase>: <number/claim twist>", "<Bold claim> | <Search phrase>", "<Question about the search phrase>?"

STEP 3 - DESCRIPTION:
- "description_hook": first two lines (each <= 90 chars). Together they are the search snippet: line 1 must contain the search phrase and give a reason to watch; line 2 adds the hook/stakes.
- "summary": 2-3 short lines summarising what happens in the clip (grounded in the quote), with a loop-friendly closing line.

STEP 4 - TAGS: 10-15 tags, total under 500 characters (commas and quotes count). Use specific player names, teams, series, tournament names, the search phrase and its spelling variants, plus a few language/format tags. No unrelated stuffing. Spell every person name exactly as in the glossary.

STEP 5 - HASHTAGS: 3-5 hashtags (each starts with #) related to the clip; always include #shorts.

STEP 6 - "comment_bait": one line question inviting replies, grounded in the clip.

LANGUAGE: Write title, description and comment_bait in {language_name}. Keep names/terms in English where people actually search in English. Tags can mix {language_name} and English keywords. Use the glossary spellings exactly (Tamil and English).

Never invent a number, result, quote or source. Everything must be supported by the clip or the main video metadata.
{glossary_block}{extra}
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
    glossary: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    prompts_cfg = channel.get("prompts") or {}
    meta_cfg = channel.get("metadata") or {}
    hints = ", ".join(str(h) for h in (meta_cfg.get("search_phrase_hints") or [])) or "(none given)"
    extra = ""
    if prompts_cfg.get("extra_instructions"):
        extra += f"\nCHANNEL NOTES: {prompts_cfg['extra_instructions'].strip()}\n"
    if prompts_cfg.get("voice_profile"):
        extra += f"VOICE: {prompts_cfg['voice_profile'].strip()}\n"
    gloss = _glossary_for(channel, glossary)
    system = METADATA_SYSTEM.format(
        display=channel.get("display_name") or channel["name"],
        hints=hints,
        language_name=_language_name(channel.get("language", "en")),
        glossary_block=terms.glossary_prompt_block(gloss),
        extra=extra,
    )
    tags = ", ".join(str(t) for t in (video_meta.get("tags") or [])[:20])
    # Transcript context around the clip (+/- 60 s) for grounding names/links.
    ctx_window = transcript.format_context(moment.get("start", 0.0), moment.get("end", 0.0), pad=60.0) if transcript is not None else ""
    ctx = transcript.format_for_prompt() if transcript is not None else ""
    user = (
        f"MAIN VIDEO TITLE: {video_meta.get('title', '')}\n"
        f"MAIN VIDEO DESCRIPTION (first 1200 chars): {str(video_meta.get('description', ''))[:1200]}\n"
        f"MAIN VIDEO TAGS: {tags}\n"
        f"MAIN VIDEO URL: {video_meta.get('webpage_url') or ('https://www.youtube.com/watch?v=' + str(video_meta.get('video_id', '')))}\n\n"
        f"CLIP ({fmt_time(moment['start'])} - {fmt_time(moment['end'])}, {float(moment.get('duration', float(moment['end']) - float(moment['start']))):.1f}s, format: {format_name}):\n"
        f"QUOTE: {moment['quote']}\n"
        f"SPOKEN HOOK: {hook_pack.get('spoken_hook', '')}\n"
        f"ON-SCREEN HOOK: {hook_pack.get('on_screen_hook', '')}\n"
        f"WHY IT WORKS: {moment.get('why', '')}\n"
        f"CATEGORY: {moment.get('category', '')}\n\n"
        f"TRANSCRIPT CONTEXT (+/- 60 s around the clip; * marks the clip):\n{ctx_window}"
    )
    if len(ctx) <= 35000:
        user += f"\n\nFULL TRANSCRIPT (for names/context):\n{ctx}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def write_metadata_raw(
    llm: Any,
    moment: dict[str, Any],
    hook_pack: dict[str, Any],
    transcript: Transcript,
    video_meta: dict[str, Any],
    channel: dict,
    format_name: str,
    glossary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    messages = build_metadata_messages(moment, hook_pack, transcript, video_meta, channel, format_name, glossary=glossary)
    raw = llm.chat_json(messages)
    return raw if isinstance(raw, dict) else {}
