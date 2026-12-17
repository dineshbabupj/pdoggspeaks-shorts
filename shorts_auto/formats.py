"""Short formats and the weekly format-mix rotation.

Every Short gets a NEW first line and captions, and formats rotate so the
channel never looks like one mass-produced template:

- hook_card        bold on-screen hook + AI voice hook line over the first 2s
- stat_card        big number/stat card built from a figure actually said in the clip
- question_hook    a question card the clip answers
- commentary_intro short AI voiceover intro card (branded gradient), then the clip
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .db import DB
from .util import now_utc

FORMAT_SPECS: dict[str, dict[str, Any]] = {
    "hook_card": {
        "label": "Hook card + AI voice",
        "needs_tts": True,
        "intro": False,
        "uses_voice": True,
        "description": "Bold hook card at the top + AI voice hook line over ducked original audio.",
    },
    "stat_card": {
        "label": "Stat card",
        "needs_tts": False,
        "intro": False,
        "uses_voice": False,
        "description": "Big number/stat card for the first seconds; text-only hook, original audio.",
    },
    "question_hook": {
        "label": "Question hook",
        "needs_tts": False,
        "intro": False,
        "uses_voice": False,
        "description": "A question card the clip answers; text-only hook, original audio.",
    },
    "commentary_intro": {
        "label": "AI commentary intro",
        "needs_tts": True,
        "intro": True,
        "uses_voice": True,
        "description": "AI voiceover intro card summarising why the clip matters, then the clip.",
    },
}

DEFAULT_ROTATION = ["hook_card", "stat_card", "question_hook", "commentary_intro"]


def eligible_formats(
    enabled: list[str],
    tts_available: bool = True,
    has_stat: bool = True,
    has_question: bool = True,
) -> list[str]:
    out = []
    for name in enabled:
        spec = FORMAT_SPECS.get(name)
        if not spec:
            continue
        if spec["needs_tts"] and not tts_available:
            continue
        if name == "stat_card" and not has_stat:
            continue
        if name == "question_hook" and not has_question:
            continue
        out.append(name)
    return out


def choose_format(
    recent_formats: list[str],
    eligible: list[str],
    rotation: list[str] | None = None,
    last_format: str | None = None,
) -> str:
    """Least-used eligible format in the recent window, avoiding a back-to-back repeat."""
    eligible = [f for f in eligible if f in FORMAT_SPECS]
    if not eligible:
        raise ValueError("No eligible Short formats (check formats.enabled / TTS availability)")
    rotation = [f for f in (rotation or DEFAULT_ROTATION) if f in eligible] + [
        f for f in eligible if f not in (rotation or DEFAULT_ROTATION)
    ]
    counts = {f: 0 for f in eligible}
    for f in recent_formats:
        if f in counts:
            counts[f] += 1
    last = last_format or (recent_formats[0] if recent_formats else None)
    candidates = [f for f in eligible if f != last] or eligible
    # Rotate starting point so ties do not always pick the same format first.
    start_idx = 0
    if last and last in rotation:
        start_idx = (rotation.index(last) + 1) % len(rotation)
    ordered = rotation[start_idx:] + rotation[:start_idx]
    ordered = [f for f in ordered if f in candidates]
    return min(ordered, key=lambda f: counts[f])


def pick_format(
    db: DB,
    channel: dict,
    app_cfg: Any,
    context: dict[str, Any],
    tts_available: bool,
    now=None,
) -> str:
    """Pick this clip's format using the channel's weekly mix."""
    now = now or now_utc()
    cfg_formats = channel.get("formats") or {}
    enabled = list(cfg_formats.get("enabled") or DEFAULT_ROTATION)
    window_days = int(app_cfg.raw.get_path("formats.mix_window_days", 7)) if app_cfg is not None else 7
    rotation = list(app_cfg.raw.get_path("formats.rotation", DEFAULT_ROTATION)) if app_cfg is not None else DEFAULT_ROTATION
    recent = db.recent_formats(channel["name"], now - timedelta(days=window_days))
    recent_list = [r["format"] for r in recent if r.get("format")]
    elig = eligible_formats(
        enabled,
        tts_available=tts_available,
        has_stat=bool(str(context.get("stat_line", "")).strip()),
        has_question=bool(str(context.get("question_hook", "")).strip()),
    )
    if not elig:
        # Last resort: a text-only hook card always works without TTS/stat/question.
        return "hook_card"
    return choose_format(recent_list, elig, rotation)
