"""Visual edit styles ("style templates") for rendered Shorts.

A style controls the look of a Short independently of its hook format
(``hook_card`` / ``stat_card`` / ...):

- caption font, size, colours, outline and position
- optional top headline strip
- framing bars
- zoom/punch-in pattern and shot lengths
- arrow / sticker / pull-quote overlays
- shot transition (cut, dip to black, white flash)
- audio normalisation (loudness / true peak / LRA)

``news_clean`` is the default and reproduces the previous look exactly
(including the old FFmpeg filter graph). The other styles are opt-in.

Tamil/Indic captions in the newer styles use the bundled
``fonts/NotoSansTamil-Bold.ttf`` (SIL Open Font License, see
``fonts/OFL.txt``). If the bundled file is missing, rendering safely falls
back to the system/config caption font.
"""
from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

from ..util import get_tz, sha1_short

STYLES_DIR = Path(__file__).resolve().parent
FONTS_DIR = STYLES_DIR / "fonts"
BUNDLED_TAMIL_FONT = FONTS_DIR / "NotoSansTamil-Bold.ttf"
BUNDLED_TAMIL_LICENSE = FONTS_DIR / "OFL.txt"
BUNDLED_TAMIL_FAMILY = "Noto Sans Tamil"
DEFAULT_STYLE = "news_clean"

INDIC_LANGUAGES = ("ta", "hi", "te", "ml", "kn", "bn", "mr", "gu", "pa", "or", "si")

DEFAULT_ZOOM_PATTERN = [1.0, 1.09, 1.04, 1.11, 1.0, 1.07, 1.03]
DEFAULT_SHOT_LENGTHS = [3.6, 4.4, 3.0, 5.0, 3.3, 4.7]

_AUDIO = {"lufs": -14.0, "true_peak_db": -1.5, "lra": 11}


def _empty_bars() -> dict[str, Any]:
    return {
        "top": 0,
        "bottom": 0,
        "colour": "0x000000",
        "accent_lines": False,
        "accent_line_height": 0,
    }


def _no_headline() -> dict[str, Any]:
    return {
        "enabled": False,
        "font": None,
        "source": "on_screen_hook",
        "font_size": 0,
        "y": 0,
        "max_chars": 22,
        "max_lines": 2,
        "text_colour": "&H00101010",
        "box_colour": "&H0000D4FF",
        "outline": 0,
    }


# ASS colours are &HAABBGGRR (BGR order). Raw hex colours are 0xRRGGBB.
STYLE_SPECS: dict[str, dict[str, Any]] = {
    "news_clean": {
        "label": "News clean (default)",
        "description": (
            "Unchanged current look: channel layout (blurred 16:9 panel or cover), "
            "word-by-word karaoke captions in the channel accent, 3-5 s punch-in zooms, "
            "hard cuts, no extra overlays."
        ),
        "layout": None,
        "caption": {
            "font": None,
            "font_size_panel": 70,
            "font_size_cover": 78,
            "margin_v_panel": 235,
            "margin_v_cover": None,  # render.caption_margin_v (430)
            "primary": None,  # channel accent
            "secondary": "&H00FFFFFF",
            "outline_colour": "&H00120B08",
            "back_colour": "&H96000000",
            "outline": 6,
            "shadow": 2,
            "bold": -1,
            "max_chars": 24,
            "max_words": 4,
            "margin_l": 70,
            "margin_r": 70,
        },
        "headline_strip": _no_headline(),
        "framing_bars": _empty_bars(),
        "zoom": {"pattern": list(DEFAULT_ZOOM_PATTERN), "shot_lengths": list(DEFAULT_SHOT_LENGTHS)},
        "transition": {"type": "cut", "duration": 0.0},
        "overlays": {"arrow": False, "stickers": False, "pull_quote": False},
        "audio": dict(_AUDIO),
        "uses_bundled_font": False,
    },
    "behindwoods_quote": {
        "label": "Behindwoods-style quote",
        "description": (
            "Vertical interview crop (cover layout), big bold yellow/white Tamil lower-third "
            "captions, red arrow pointing at the speaker, punch-in zooms, pull-quote card at "
            "the start and quick dip-to-black transitions."
        ),
        "layout": "cover",
        "caption": {
            "font": "bundled_tamil",
            "font_size_panel": 82,
            "font_size_cover": 86,
            "margin_v_panel": 250,
            "margin_v_cover": 300,
            "primary": "&H0000E6FF",  # bright yellow (0xFFE600)
            "secondary": "&H00FFFFFF",
            "outline_colour": "&H00101010",
            "back_colour": "&H96000000",
            "outline": 8,
            "shadow": 3,
            "bold": -1,
            "max_chars": 18,
            "max_words": 3,
            "margin_l": 60,
            "margin_r": 60,
        },
        "headline_strip": _no_headline(),
        "framing_bars": _empty_bars(),
        "zoom": {
            "pattern": [1.0, 1.14, 1.06, 1.18, 1.03, 1.11],
            "shot_lengths": [3.0, 3.4, 2.8, 3.6, 2.9, 3.2],
        },
        "transition": {"type": "dip_black", "duration": 0.14},
        "overlays": {"arrow": True, "stickers": False, "pull_quote": True},
        "audio": dict(_AUDIO),
        "uses_bundled_font": True,
    },
    "gallata_headline": {
        "label": "Gallata-style headline",
        "description": (
            "Bold yellow Tamil headline strip at the top, black framing bars with accent "
            "lines, emoji-style sparkle/alert accents, quick cuts with white-flash "
            "transitions and tighter punch-ins."
        ),
        "layout": "blur_frame",
        "caption": {
            "font": "bundled_tamil",
            "font_size_panel": 76,
            "font_size_cover": 84,
            "margin_v_panel": 235,
            "margin_v_cover": 400,
            "primary": "&H0000EBFF",  # bright yellow (0xFFEB00)
            "secondary": "&H00FFFFFF",
            "outline_colour": "&H00101010",
            "back_colour": "&H96000000",
            "outline": 8,
            "shadow": 3,
            "bold": -1,
            "max_chars": 20,
            "max_words": 4,
            "margin_l": 60,
            "margin_r": 60,
        },
        "headline_strip": {
            "enabled": True,
            "font": "bundled_tamil",
            "source": "on_screen_hook",
            "font_size": 64,
            "y": 155,
            "max_chars": 22,
            "max_lines": 2,
            "text_colour": "&H00101010",
            "box_colour": "&H0000D4FF",  # yellow box (0xFFD400)
            "outline": 16,
        },
        "framing_bars": {
            "top": 120,
            "bottom": 120,
            "colour": "0x000000",
            "accent_lines": True,
            "accent_line_height": 8,
        },
        "zoom": {
            "pattern": [1.0, 1.10, 1.16, 1.04, 1.12, 1.02],
            "shot_lengths": [2.2, 2.6, 2.0, 2.8, 2.4, 2.1],
        },
        "transition": {"type": "flash_white", "duration": 0.12},
        "overlays": {"arrow": False, "stickers": True, "pull_quote": False},
        "audio": dict(_AUDIO),
        "uses_bundled_font": True,
    },
    "podcast_highlight": {
        "label": "Podcast highlight",
        "description": (
            "Clean podcast look: cyan topic chip at the top, bold white captions with cyan "
            "highlights, tiny bottom accent bar, slow punch-ins and hard cuts."
        ),
        "layout": None,
        "caption": {
            "font": "bundled_tamil",
            "font_size_panel": 74,
            "font_size_cover": 80,
            "margin_v_panel": 235,
            "margin_v_cover": None,
            "primary": "&H00FFE500",  # cyan (0x00E5FF)
            "secondary": "&H00FFFFFF",
            "outline_colour": "&H00101010",
            "back_colour": "&H96000000",
            "outline": 7,
            "shadow": 2,
            "bold": -1,
            "max_chars": 24,
            "max_words": 4,
            "margin_l": 70,
            "margin_r": 70,
        },
        "headline_strip": {
            "enabled": True,
            "font": "bundled_tamil",
            "source": "on_screen_hook",
            "font_size": 50,
            "y": 120,
            "max_chars": 28,
            "max_lines": 1,
            "text_colour": "&H00101010",
            "box_colour": "&H00FFE500",  # cyan box (0x00E5FF)
            "outline": 12,
        },
        "framing_bars": {
            "top": 0,
            "bottom": 8,
            "colour": "0x00E5FF",
            "accent_lines": False,
            "accent_line_height": 0,
        },
        "zoom": {
            "pattern": [1.0, 1.05, 1.0, 1.08, 1.02],
            "shot_lengths": [4.2, 4.8, 3.8, 5.0],
        },
        "transition": {"type": "cut", "duration": 0.0},
        "overlays": {"arrow": False, "stickers": False, "pull_quote": False},
        "audio": dict(_AUDIO),
        "uses_bundled_font": True,
    },
    "arasiyal_poster": {
        "label": "Arasiyal-style poster panel",
        "description": (
            "Free Tamil political-news poster look: a static crimson/red procedural poster "
            "collage with brush-strip Tamil headline and local cutout on top (~30%), zoomed "
            "source video below, slow punch-ins, hard cuts, no burned-in captions and our own "
            "'சவுக்கு வகையறா' / @SavukkuVagayara brand watermark."
        ),
        "layout": "poster_panel",
        "caption": {
            # Captions are intentionally not rendered for this style; the caption
            # block still carries the on-screen headline budget used by the hook
            # writer and pre-upload gate.
            "enabled": False,
            "font": "bundled_tamil",
            "font_size_panel": 60,
            "font_size_cover": 60,
            "margin_v_panel": 235,
            "margin_v_cover": None,
            "primary": "&H0000D4FF",  # yellow (0xFFD400)
            "secondary": "&H00FFFFFF",
            "outline_colour": "&H00140A14",
            "back_colour": "&H96000000",
            "outline": 6,
            "shadow": 2,
            "bold": -1,
            "max_chars": 96,
            "max_words": 16,
            "margin_l": 70,
            "margin_r": 70,
        },
        "poster": {
            "enabled": True,
            # Measured @arasiyalxai Variant A geometry: static poster top 0-578 (~30%),
            # anchor/source video 578-1920 (~70%). Configurable per channel/style.
            "height": 578,
            "brand": "சவுக்கு வகையறா",
            "handle": "@SavukkuVagayara",
            "watermark": True,
            "cutout": True,
            "max_lines": 4,
        },
        "on_screen_rule": (
            '2. "on_screen_hooks": 5 bold poster headlines for the static top poster panel '
            "(the poster replaces the old 2-second overlay and stays visible for the whole Short). "
            "Each headline must use DIFFERENT words from the spoken hook and work as a complete "
            "2-4 line Tamil news poster headline when wrapped automatically: big, concrete, "
            "readable, naming the people/party/issue and a grounded number if the quote has one. "
            "HARD poster-size limit for this edit style: at most {max_chars} characters AND at most "
            "{max_words} words each. No new facts, names or numbers that are not in the clip quote "
            "or main video title."
        ),
        "headline_strip": _no_headline(),
        "framing_bars": _empty_bars(),
        "zoom": {
            "pattern": [1.0, 1.04, 1.0, 1.06, 1.02, 1.05],
            "shot_lengths": [3.4, 4.0, 3.2, 4.4, 3.6, 3.8],
        },
        "transition": {"type": "cut", "duration": 0.0},
        "overlays": {"arrow": False, "stickers": False, "pull_quote": False},
        "audio": dict(_AUDIO),
        "uses_bundled_font": True,
    },
}

DEFAULT_ON_SCREEN_RULE = (
    '2. "on_screen_hooks": 5 short text overlays for the first 2 seconds (DIFFERENT words '
    "from the spoken hook - the screen should say what the voice does not; big, concrete, "
    "readable; this is the visual change marker for the first two seconds). HARD caption-size "
    "limit for this edit style: at most {max_chars} characters AND at most {max_words} words each."
)


def on_screen_hook_rule(style_name: str | None, max_chars: int, max_words: int) -> str:
    """Prompt text for the hook writer's on-screen candidates (style-aware).

    Default styles keep the original "first 2 seconds" wording; the poster
    style replaces it with a poster-headline instruction.
    """
    spec = get_style(style_name)
    template = spec.get("on_screen_rule") or DEFAULT_ON_SCREEN_RULE
    return str(template).format(max_chars=int(max_chars), max_words=int(max_words))


def style_names() -> list[str]:
    return list(STYLE_SPECS)


def get_style(name: str | None) -> dict[str, Any]:
    """Return the spec for ``name`` (None/empty -> news_clean)."""
    key = str(name or DEFAULT_STYLE).strip()
    if key not in STYLE_SPECS:
        raise ValueError(f"Unknown style '{key}' (known: {', '.join(style_names())})")
    return STYLE_SPECS[key]


def resolve_layout(style_name: str | None, channel_layout: str) -> str:
    spec = get_style(style_name)
    return str(spec.get("layout") or channel_layout or "blur_frame")


def bundled_font_available() -> bool:
    try:
        return BUNDLED_TAMIL_FONT.is_file() and BUNDLED_TAMIL_FONT.stat().st_size > 10_000
    except OSError:
        return False


def is_indic_language(language: str | None) -> bool:
    return str(language or "en").split("-")[0].lower() in INDIC_LANGUAGES


def font_for_style(
    style_name: str | None,
    language: str,
    render_cfg: Any,
    default_font: str,
    section: str = "caption",
) -> str:
    """Font family for a style's caption/card/headline, preferring the bundled bold Tamil font.

    Falls back to ``default_font`` (the existing config/system font) when the
    style does not request the bundled font, the language is not Indic, or the
    bundled file is missing/empty.
    """
    spec = get_style(style_name)
    font_choice = (spec.get(section) or {}).get("font") or (spec.get("caption") or {}).get("font")
    if font_choice == "bundled_tamil" and is_indic_language(language) and bundled_font_available():
        return BUNDLED_TAMIL_FAMILY
    return default_font


def caption_font(
    style_name: str | None,
    language: str,
    render_cfg: Any,
    default_font: str,
) -> str:
    """Font family for captions (see ``font_for_style``)."""
    return font_for_style(style_name, language, render_cfg, default_font, section="caption")


def prepare_fonts(style_name: str | None, work_dir: str | Path) -> bool:
    """Copy the bundled font into ``work_dir/fonts`` for FFmpeg's ``fontsdir``.

    Returns True only when a font was copied (so callers add ``fontsdir=fonts``
    to the ``ass`` filters). Returns False for styles that do not use the
    bundled font or when it is missing (safe fallback).
    """
    spec = get_style(style_name)
    if not spec.get("uses_bundled_font") or not bundled_font_available():
        return False
    dest_dir = Path(work_dir) / "fonts"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / BUNDLED_TAMIL_FONT.name
    try:
        if not dest.exists() or dest.stat().st_size != BUNDLED_TAMIL_FONT.stat().st_size:
            shutil.copyfile(BUNDLED_TAMIL_FONT, dest)
    except OSError:
        return False
    return True


def style_has_overlays(style_name: str | None) -> bool:
    spec = get_style(style_name)
    ov = spec.get("overlays") or {}
    return bool(spec.get("headline_strip", {}).get("enabled") or ov.get("arrow") or ov.get("stickers") or ov.get("pull_quote"))


def plan_shots_for_style(clip_duration: float, style_name: str | None = None) -> list[dict[str, float]]:
    """Split clip into style-specific shots with punch-in zoom values."""
    spec = get_style(style_name)
    zoom_cfg = spec.get("zoom") or {}
    pattern = list(zoom_cfg.get("pattern") or DEFAULT_ZOOM_PATTERN)
    lengths = list(zoom_cfg.get("shot_lengths") or DEFAULT_SHOT_LENGTHS)
    shots: list[dict[str, float]] = []
    t = 0.0
    i = 0
    while t < clip_duration - 0.05:
        length = float(lengths[i % len(lengths)])
        end = min(clip_duration, t + length)
        remaining = clip_duration - end
        if 0 < remaining < 1.8:  # absorb tiny tail into this shot
            end = clip_duration
        shots.append({"start": round(t, 3), "end": round(end, 3), "zoom": float(pattern[i % len(pattern)])})
        t = end
        i += 1
    return shots


# ------------------------------------------------------------------ rotation

def _channel_tz(channel: Any) -> str:
    sched = channel.get("schedule") if hasattr(channel, "get") else None
    if isinstance(sched, dict) and sched.get("timezone"):
        return str(sched["timezone"])
    try:
        tz = channel.timezone
        if tz:
            return str(tz)
    except Exception:
        pass
    return "Asia/Kolkata"


def _channel_name(channel: Any) -> str:
    try:
        return str(channel.name)
    except Exception:
        return str(channel.get("name", "channel")) if hasattr(channel, "get") else "channel"


def _style_cfg(channel: Any) -> dict[str, Any]:
    cfg = channel.get("styles") if hasattr(channel, "get") else None
    if not isinstance(cfg, dict):
        cfg = {}
    return cfg


def _slot_key(slot: Any, tz_name: str) -> str:
    """Local HH:MM for a slot datetime (empty string when slot is None)."""
    if slot is None:
        return ""
    try:
        return slot.astimezone(get_tz(tz_name)).strftime("%H:%M")
    except Exception:
        return ""


def styles_summary(channel: Any) -> dict[str, Any]:
    """Public (dashboard/log friendly) view of a channel's style config."""
    cfg = _style_cfg(channel)
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "default": str(cfg.get("default") or DEFAULT_STYLE),
        "slot_rotation": dict(cfg.get("slot_rotation") or {}),
        "weights": dict(cfg.get("weights") or {}),
    }


def resolve_style(
    channel: Any,
    app: Any,
    slot: Any = None,
    override: str | None = None,
) -> str:
    """Pick the edit style for one run/clip.

    - explicit ``override`` (CLI ``--style``) always wins;
    - when the channel's ``styles.enabled`` is false (the safe default until the
      owner approves the demo clips) the channel's default style is used
      (``news_clean`` = current look);
    - when enabled, a ``slot_rotation`` entry matching the publish slot's local
      HH:MM (e.g. 12:00 / 19:00 IST) wins;
    - otherwise positive ``weights`` pick deterministically from the slot, else
      the default style.
    """
    if override:
        get_style(override)
        return str(override).strip()
    default = str(_style_cfg(channel).get("default") or DEFAULT_STYLE)
    get_style(default)
    cfg = _style_cfg(channel)
    if not bool(cfg.get("enabled", False)):
        return default
    if slot is not None:
        tz_name = _channel_tz(channel)
        key = _slot_key(slot, tz_name)
        rotation = cfg.get("slot_rotation") or {}
        if isinstance(rotation, dict):
            if key in rotation:
                chosen = str(rotation[key] or default)
                get_style(chosen)
                return chosen
        weights = cfg.get("weights") or {}
        if isinstance(weights, dict):
            clean: list[tuple[str, float]] = []
            for name, weight in weights.items():
                try:
                    w = float(weight)
                except (TypeError, ValueError):
                    continue
                get_style(str(name))
                if w > 0:
                    clean.append((str(name), w))
            if clean:
                total = sum(w for _, w in clean)
                # integer-friendly deterministic point from the local date+slot
                try:
                    local_stamp = slot.astimezone(get_tz(tz_name)).strftime("%Y-%m-%d %H:%M")
                except Exception:
                    local_stamp = str(slot)
                point = (int(sha1_short(f"{_channel_name(channel)}:{local_stamp}", 8), 16) % 1_000_000) / 1_000_000 * total
                acc = 0.0
                for name, w in clean:
                    acc += w
                    if point < acc:
                        return name
                return clean[-1][0]
    return default


def validate_style_config(channel_name: str, cfg: Any) -> list[str]:
    """Return config validation issues for a channel's ``styles`` block."""
    issues: list[str] = []
    if cfg is None:
        return issues
    if not isinstance(cfg, dict):
        return [f"{channel_name}: styles must be a mapping"]
    default = cfg.get("default")
    if default is not None and str(default) not in STYLE_SPECS:
        issues.append(f"{channel_name}: styles.default '{default}' is not a known style ({', '.join(style_names())})")
    rotation = cfg.get("slot_rotation")
    if rotation is not None:
        if not isinstance(rotation, dict):
            issues.append(f"{channel_name}: styles.slot_rotation must be a mapping of HH:MM -> style")
        else:
            for slot, style in rotation.items():
                s = str(slot)
                parts = s.split(":")
                ok_time = len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit() and 0 <= int(parts[0]) <= 23 and 0 <= int(parts[1]) <= 59
                if not ok_time:
                    issues.append(f"{channel_name}: styles.slot_rotation key '{slot}' is not HH:MM")
                if str(style) not in STYLE_SPECS:
                    issues.append(f"{channel_name}: styles.slot_rotation[{slot}] '{style}' is not a known style ({', '.join(style_names())})")
    weights = cfg.get("weights")
    if weights is not None:
        if not isinstance(weights, dict):
            issues.append(f"{channel_name}: styles.weights must be a mapping of style -> weight")
        else:
            for style, weight in weights.items():
                if str(style) not in STYLE_SPECS:
                    issues.append(f"{channel_name}: styles.weights '{style}' is not a known style ({', '.join(style_names())})")
                try:
                    if float(weight) <= 0:
                        issues.append(f"{channel_name}: styles.weights['{style}'] must be > 0")
                except (TypeError, ValueError):
                    issues.append(f"{channel_name}: styles.weights['{style}'] is not a number")
    return issues


def copy_spec(name: str | None) -> dict[str, Any]:
    """Deep copy of a style spec (safe for callers to mutate)."""
    return copy.deepcopy(get_style(name))
