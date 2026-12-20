"""Free procedural poster panel for the ``arasiyal_poster`` edit style.

The poster is built entirely from FFmpeg + libass (the bundled bold Tamil font)
and Python's standard library:

- a crimson radial/grunge background (FFmpeg ``geq`` + ``noise`` + ``vignette``);
- ASS vector drawings (``\\p1``) for brush-strip headline bands, the brand chip,
  a scales-of-justice motif, sparkles and halftone/beam background accents;
- 2-4 wrapped Tamil headline lines taken from the grounded hook fields;
- optional local cutout of the speaker from the clip using MODNet ONNX
  (``onnxruntime`` + ``numpy`` + FFmpeg raw pipes, model cached under
  ``cache/models/``).  If the model/runtime/network is unavailable the poster
  falls back cleanly to the procedural-only design, so rendering never depends
  on a paid API or a new mandatory package.

Text shaping is done by libass using the bundled ``Noto Sans Tamil`` font, so
Tamil vowel signs/pulli compose correctly even when Pillow lacks Raqm.

The layout is authored in a canonical 1080x880 design space and scaled to the
configured poster height (default 578 px = the measured @arasiyalxai Variant A
top-poster / bottom-video split), so the poster height stays configurable.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import random
import re
import subprocess
import unicodedata
import urllib.request
from pathlib import Path
from typing import Any

from . import ass as assmod
from . import styles as styles_mod
from .probe import CommandError, probe_media, run_cmd

log = logging.getLogger("shorts_auto.poster")

CANON_W, CANON_H = 1080.0, 880.0
POSTER_W = 1080
POSTER_H = 578
FULL_W, FULL_H = 1080, 1920
POSTER_FONT = styles_mod.BUNDLED_TAMIL_FAMILY

MODEL_URL = "https://huggingface.co/Xenova/modnet/resolve/main/onnx/model.onnx"
MODEL_FILENAME = "modnet.onnx"
MODEL_MIN_BYTES = 20_000_000
MODEL_CACHE_DIR = Path(__file__).resolve().parent.parent / "cache" / "models"

# Palette (raw hex RRGGBB)
RED = "C8102E"
DARK_RED = "8E0C1E"
DEEP_RED = "3A060B"
MAROON = "6F0A16"
YELLOW = "FFD400"
GOLD = "FFB300"
ORANGE = "FF5A1F"
WHITE = "FFFFFF"
BLACK = "101010"
INK = "1A0204"

_TREATMENTS = [
    # (strip colour, text colour, outline colour, outline scale, shadow scale)
    (RED, WHITE, "260306", 1.0, 1.0),
    # Dark text on yellow: white keyline, no shadow, so counters stay open.
    (YELLOW, BLACK, WHITE, 0.62, 0.0),
    ("A50D22", YELLOW, "160204", 1.0, 1.0),
    (BLACK, WHITE, RED, 1.0, 1.0),
]


class PosterError(Exception):
    pass


# ------------------------------------------------------------------ geometry


class _Frame:
    """Canonical 1080x880 design space -> actual poster pixel space."""

    def __init__(self, width: int = POSTER_W, height: int = POSTER_H):
        self.width = max(2, int(width))
        self.height = max(2, int(height))
        self.sx = self.width / CANON_W
        self.sy = self.height / CANON_H
        # Uniform scale for icons/text-strokes so they never look squashed.
        self.u = min(self.sx, self.sy)

    def p(self, x: float, y: float) -> tuple[float, float]:
        return (x * self.sx, y * self.sy)

    def pts(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return [self.p(x, y) for x, y in points]

    def s(self, value: float) -> float:
        return value * self.u


def poster_height(poster_cfg: dict[str, Any] | None, frame_h: int = FULL_H) -> int:
    """Configured poster top height, clamped so the video panel keeps room."""
    cfg = poster_cfg or {}
    try:
        raw = int(cfg.get("height") or POSTER_H)
    except (TypeError, ValueError):
        raw = POSTER_H
    ceiling = max(240, int(frame_h) - 420)
    return max(240, min(ceiling, raw))


# ------------------------------------------------------------------ ASS helpers


def _bgr(color: str) -> str:
    """Raw RRGGBB -> ASS override colour '&HBBGGRR&' (no alpha)."""
    s = str(color or WHITE).strip().lstrip("#")
    if s.lower().startswith("0x"):
        s = s[2:]
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", s):
        s = WHITE
    return f"&H{s[4:6].upper()}{s[2:4].upper()}{s[0:2].upper()}&"


def _style_line(
    name: str,
    font: str,
    size: int,
    primary: str,
    secondary: str = "&H00FFFFFF",
    outline_colour: str = "&H00140A14",
    back_colour: str = "&HFF000000",
    bold: int = -1,
    border_style: int = 1,
    outline: float = 0,
    shadow: float = 0,
    alignment: int = 7,
    margin_l: int = 0,
    margin_r: int = 0,
    margin_v: int = 0,
    spacing: float = 0,
) -> str:
    return (
        f"Style: {name},{font},{size},{primary},{secondary},{outline_colour},{back_colour},"
        f"{bold},0,0,0,100,100,{spacing},0,{border_style},{outline},{shadow},{alignment},"
        f"{margin_l},{margin_r},{margin_v},1"
    )


def _ass_doc(styles: list[str], events: list[str], width: int = POSTER_W, height: int = POSTER_H) -> str:
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {int(width)}\n"
        f"PlayResY: {int(height)}\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 2\n"
        "YCbCr Matrix: TV.709\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        + "\n".join(styles)
        + "\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        + "\n".join(events)
        + "\n"
    )


def _clean_text(text: Any) -> str:
    t = str(text or "")
    t = t.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    t = re.sub(r"\s+", " ", t).strip()
    # Never let model text inject ASS override blocks or drawing commands.
    t = t.replace("{", "(").replace("}", ")").replace("\\", "/")
    return t


def _ass_cs(seconds: float) -> str:
    return assmod.format_ass_time(seconds)


def _dialogue(layer: int, style: str, text: str, start: float = 0.0, end: float = 8.0) -> str:
    return f"Dialogue: {layer},{_ass_cs(start)},{_ass_cs(end)},{style},,0,0,0,,{text}"


# --------------------------------------------------------------- text planning


def visual_units(text: str) -> float:
    """Rough rendered width in ems, treating Tamil vowel signs/pulli as zero-width."""
    units = 0.0
    for ch in str(text or ""):
        if ch.isspace():
            units += 0.36
        elif unicodedata.category(ch) in ("Mn", "Mc"):
            continue
        elif ord(ch) < 128:
            units += 0.56 if ch.isalnum() else 0.34
        else:
            units += 0.72
    return units


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", _clean_text(text)).strip().lower()


def _token_overlap(a: str, b: str) -> float:
    ta = {w.strip(".,!?;:\"'()[]{}") for w in a.lower().split() if len(w.strip(".,!?;:\"'()[]{}")) > 1}
    tb = {w.strip(".,!?;:\"'()[]{}") for w in b.lower().split() if len(w.strip(".,!?;:\"'()[]{}")) > 1}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


def _number_tokens(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?%?", str(text or "")))


def _balance_lines(words: list[str], max_lines: int = 4) -> list[str]:
    """Split words into 2-4 visually balanced lines (order preserved)."""
    if not words:
        return []
    total_units = sum(visual_units(w) for w in words) + 0.36 * max(0, len(words) - 1)
    target = 14.5
    n_lines = max(1, min(max_lines, len(words), int(math.ceil(total_units / target))))
    if n_lines == 1 or len(words) == 1:
        return [" ".join(words)]
    n = len(words)
    wu = [visual_units(w) for w in words]
    prefix = [0.0]
    for u in wu:
        prefix.append(prefix[-1] + u)

    def seg_units(i: int, j: int) -> float:
        return (prefix[j] - prefix[i]) + 0.36 * max(0, j - i - 1)

    avg = seg_units(0, n) / n_lines
    inf = 1e18
    dp = [[inf] * (n + 1) for _ in range(n_lines + 1)]
    back = [[0] * (n + 1) for _ in range(n_lines + 1)]
    dp[0][0] = 0.0
    for k in range(1, n_lines + 1):
        for j in range(k, n + 1):
            for i in range(k - 1, j):
                if dp[k - 1][i] >= inf:
                    continue
                u = seg_units(i, j)
                cost = (u - avg) ** 2
                if u > 18.5:
                    cost += (u - 18.5) ** 2 * 12.0
                if u < 3.0 and k > 1:
                    cost += (3.0 - u) ** 2 * 3.0
                cand = dp[k - 1][i] + cost
                if cand < dp[k][j]:
                    dp[k][j] = cand
                    back[k][j] = i
    lines: list[str] = []
    j = n
    for k in range(n_lines, 0, -1):
        i = back[k][j]
        lines.append(" ".join(words[i:j]))
        j = i
    lines.reverse()
    return [ln for ln in lines if ln]


def choose_headline_lines(overlay: dict[str, Any] | None, max_lines: int = 4) -> list[str]:
    """Pick and wrap the poster headline from grounded hook fields.

    The primary text is the LLM's ``on_screen_hook`` (written for the poster by
    the style-aware hook prompt).  If an older/short hook is supplied, grounded
    companion fields (question, stat, spoken hook) are appended until the poster
    has a readable multi-line headline - never any new facts or names.
    """
    overlay = overlay or {}
    main = _clean_text(overlay.get("on_screen_hook") or overlay.get("hook_text") or "")
    parts: list[str] = [main] if main else []
    extras = [
        _clean_text(overlay.get("question_hook") or ""),
        _clean_text(overlay.get("stat_line") or ""),
        _clean_text(overlay.get("spoken_hook") or ""),
    ]
    used = " ".join(parts)

    def units_of(text: str) -> float:
        return visual_units(text) + 0.36 * max(0, len(text.split()) - 1)

    for extra in extras:
        if not extra or len(parts) >= 3:
            break
        if units_of(used) >= 46.0:
            break
        folded_extra = _fold(extra)
        if not folded_extra or folded_extra in _fold(used):
            continue
        if units_of(extra) < 3.5:
            # A bare number/word adds noise on its own; skip unless longer.
            continue
        if _token_overlap(extra, used) >= 0.6:
            continue
        if _number_tokens(extra) & _number_tokens(used):
            # Never repeat a grounded number (e.g. 2025) in overlapping fields.
            continue
        if units_of(used + " " + extra) > 68.0:
            continue
        parts.append(extra)
        used = " ".join(parts)
    words = used.split()
    while len(words) > 26:
        words = words[:-1]
    return _balance_lines(words, max_lines=max(1, int(max_lines or 4)))


# ------------------------------------------------------------- vector drawings


def _poly(points: list[tuple[float, float]]) -> str:
    if not points:
        return ""
    x0, y0 = points[0]
    parts = [f"m {x0:.1f} {y0:.1f}"]
    for x, y in points[1:]:
        parts.append(f"l {x:.1f} {y:.1f}")
    return " ".join(parts)


def _circle_poly(cx: float, cy: float, radius: float, steps: int = 28) -> list[tuple[float, float]]:
    return [
        (cx + radius * math.cos(2 * math.pi * i / steps), cy + radius * math.sin(2 * math.pi * i / steps))
        for i in range(steps)
    ]


def _star_points(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    k = r * 0.24
    return [
        (cx, cy - r), (cx + k, cy - k), (cx + r, cy), (cx + k, cy + k),
        (cx, cy + r), (cx - k, cy + k), (cx - r, cy), (cx - k, cy - k),
    ]


def _brush_points(
    fr: _Frame, cx: float, cy: float, width: float, height: float, seed: int
) -> list[tuple[float, float]]:
    """Rough horizontal brush-stroke polygon with jagged bristle ends (canonical in)."""
    rnd = random.Random(seed)
    x0 = max(18.0, cx - width / 2.0)
    x1 = min(CANON_W - 18.0, cx + width / 2.0)
    y0 = cy - height / 2.0
    y1 = cy + height / 2.0
    pts: list[tuple[float, float]] = []
    steps = 11
    pts.append((x0 + rnd.uniform(-4, 8), y0 + rnd.uniform(2, 7)))
    for k in range(1, steps):
        x = x0 + (x1 - x0) * k / steps
        pts.append((x, y0 + rnd.uniform(-2.1, 2.1)))
    pts += [
        (x1 - rnd.uniform(0, 8), y0 + height * 0.14),
        (x1 + rnd.uniform(0, 12), y0 + height * 0.34),
        (x1 - rnd.uniform(2, 12), cy + rnd.uniform(-3, 3)),
        (x1 + rnd.uniform(0, 10), y1 - height * 0.32),
        (x1 - rnd.uniform(4, 14), y1 - height * 0.12),
    ]
    for k in range(steps - 1, 0, -1):
        x = x0 + (x1 - x0) * k / steps
        pts.append((x, y1 + rnd.uniform(-2.1, 2.1)))
    pts += [
        (x0 + rnd.uniform(2, 12), y1 - height * 0.16),
        (x0 - rnd.uniform(0, 12), y1 - height * 0.34),
        (x0 + rnd.uniform(0, 10), cy + rnd.uniform(-3, 3)),
        (x0 - rnd.uniform(0, 10), y0 + height * 0.33),
        (x0 + rnd.uniform(2, 10), y0 + height * 0.14),
    ]
    return fr.pts(pts)


def _scales_path(fr: _Frame, cx: float, cy: float, s: float = 1.0) -> str:
    """Stylised scales-of-justice icon as one ASS drawing path (canonical anchor)."""
    fx, fy = fr.p(cx, cy)
    k = s * fr.u

    def p(x: float, y: float) -> tuple[float, float]:
        return (fx + x * k, fy + y * k)

    def poly(*pts: tuple[float, float]) -> str:
        return _poly([p(x, y) for x, y in pts])

    sub: list[str] = []
    # base and pillar
    sub.append(poly((-38, 64), (38, 64), (32, 78), (-32, 78)))
    sub.append(poly((-10, 58), (10, 58), (8, 68), (-8, 68)))
    sub.append(poly((-5, -48), (5, -48), (5, 60), (-5, 60)))
    # finial diamond
    sub.append(poly((0, -92), (11, -72), (0, -52), (-11, -72)))
    # beam
    sub.append(poly((-72, -50), (72, -50), (78, -42), (-78, -42)))
    # hangers and pans
    for side in (-1, 1):
        bx = side * 66
        sub.append(poly((bx - 2.5, -42), (bx + 2.5, -42), (bx + 22, -8), (bx - 22, -8)))
        pcx = side * 58
        sub.append(poly(
            (pcx - 34, -8), (pcx + 34, -8), (pcx + 27, 14),
            (pcx + 10, 23), (pcx - 10, 23), (pcx - 27, 14),
        ))
    return " ".join(sub)


def _gavel_path(fr: _Frame, cx: float, cy: float, s: float = 1.0, angle: float = -0.55) -> str:
    fx, fy = fr.p(cx, cy)
    k = s * fr.u

    def rot(x: float, y: float) -> tuple[float, float]:
        ca, sa = math.cos(angle), math.sin(angle)
        return (fx + (x * ca - y * sa) * k, fy + (x * sa + y * ca) * k)

    def poly(*pts: tuple[float, float]) -> str:
        return _poly([rot(x, y) for x, y in pts])

    sub = [
        poly((-72, -46), (46, -46), (52, -34), (52, -18), (46, -6), (-72, -6), (-78, -18), (-78, -34)),
        poly((-70, -42), (-78, -42), (-92, -34), (-92, -18), (-78, -10), (-70, -10)),
        poly((44, -32), (116, -9), (116, 7), (44, -16)),
        poly((-16, 34), (50, 34), (58, 46), (50, 58), (-16, 58), (-24, 46)),
    ]
    return " ".join(sub)


def _shape_event(
    path: str,
    color: str,
    alpha: str = "00",
    layer: int = 0,
    outline: float = 0,
    outline_color: str | None = None,
    shadow: float = 0,
    shadow_color: str | None = None,
) -> str:
    if not path:
        return ""
    tags = r"{\an7\pos(0,0)\p1\bord" + f"{outline:g}" + r"\shad" + f"{shadow:g}"
    if shadow > 0 and shadow_color:
        tags += r"\4c" + _bgr(shadow_color)
    tags += r"\c" + _bgr(color) + r"\1a&H" + alpha + "&"
    if outline > 0 and outline_color:
        tags += r"\3c" + _bgr(outline_color)
    return _dialogue(layer, "Art", tags + "}" + path)


# ------------------------------------------------------------------ ASS files


def build_background_ass(width: int = POSTER_W, height: int = POSTER_H, seed: int = 0) -> str:
    """Translucent vector beams, glow discs and halftone dots for the poster base."""
    fr = _Frame(width, height)
    styles = [
        _style_line("Art", POSTER_FONT, max(12, int(fr.s(40))), "&H00FFFFFF", outline_colour="&H00000000"),
    ]
    events: list[str] = []
    # warm diagonal light beams
    events.append(_shape_event(_poly(fr.pts([(0, 96), (1080, -70), (1080, -8), (0, 216)])), YELLOW, "E0"))
    events.append(_shape_event(_poly(fr.pts([(0, 232), (1080, 52), (1080, 92), (0, 300)])), ORANGE, "E4"))
    events.append(_shape_event(_poly(fr.pts([(0, 700), (1080, 560), (1080, 610), (0, 752)])), YELLOW, "EA"))
    # large concentric glow discs behind the cutout / icon
    events.append(_shape_event(_poly(fr.pts(_circle_poly(880, 150, 285, 32))), RED, "D8"))
    events.append(_shape_event(_poly(fr.pts(_circle_poly(880, 150, 205, 30))), ORANGE, "DC"))
    events.append(_shape_event(_poly(fr.pts(_circle_poly(880, 150, 120, 28))), YELLOW, "D4"))
    events.append(_shape_event(_poly(fr.pts(_circle_poly(110, 740, 190, 28))), MAROON, "C8"))
    # halftone diamond dots fading across the top band
    rnd = random.Random(seed or 7)
    dots: list[str] = []
    for row, y in enumerate(range(22, 332, 26)):
        for col, x in enumerate(range(20 + (row % 2) * 13, 1065, 27)):
            if x > 520 and x < 980 and y > 50 and x + y < 640:
                if (row + col) % 3:
                    continue
            r = rnd.uniform(2.6, 5.4)
            dots.append(_poly(fr.pts(_star_points(x, y, r))))
    events.append(_shape_event(" ".join(dots), ORANGE, "C4"))
    # fine diagonal speed lines bottom-left
    lines: list[str] = []
    for i in range(6):
        x = 10 + i * 34
        lines.append(_poly(fr.pts([(x, 880), (x + 18, 880), (x + 118, 760), (x + 100, 760)])))
    events.append(_shape_event(" ".join(lines), YELLOW, "EB"))
    return _ass_doc(styles, [e for e in events if e], width=fr.width, height=fr.height)


def build_poster_ass(
    lines: list[str],
    brand: str = "சவுக்கு வகையறா",
    handle: str = "@SavukkuVagayara",
    width: int = POSTER_W,
    height: int = POSTER_H,
    seed: int = 0,
) -> str:
    """Front poster layer: brand chip, scales motif, brush strips and headline."""
    fr = _Frame(width, height)
    styles = [
        _style_line("Art", POSTER_FONT, max(12, int(fr.s(40))), "&H00FFFFFF", outline_colour="&H00000000"),
        _style_line(
            "Headline", POSTER_FONT, max(12, int(fr.s(60))), "&H00FFFFFF", outline_colour="&H00140A14",
            back_colour="&H80000000", outline=6, shadow=3, alignment=5,
        ),
        _style_line(
            "Brand", POSTER_FONT, max(10, int(fr.s(32))), "&H000A0A0A", outline_colour="&H000A0A0A",
            back_colour="&HFF000000", outline=0, shadow=0, alignment=5,
        ),
    ]
    events: list[str] = []
    u = fr.u

    # --- top-right scales-of-justice motif (semi-opaque gold with dark shadow)
    scales = _scales_path(fr, 928, 142, 0.92)
    events.append(_shape_event(scales, INK, "68", layer=1))
    events.append(_shape_event(_scales_path(fr, 933, 147, 0.92), INK, "58", layer=1))
    events.append(_shape_event(scales, GOLD, "44", layer=2, outline=2.5 * u, outline_color="2A0408"))
    # small gavel tucked on the left, behind the chip/headline
    events.append(_shape_event(_gavel_path(fr, 118, 246, 0.62), INK, "60", layer=1))
    events.append(_shape_event(_gavel_path(fr, 113, 241, 0.62), GOLD, "6E", layer=2, outline=2 * u, outline_color="2A0408"))

    # --- own brand chip (top-left): brand name + channel handle
    brand_clean = _clean_text(brand) or "சவுக்கு வகையறா"
    handle_clean = _clean_text(handle) or "@SavukkuVagayara"
    bsz = 44
    bw = max(286.0, min(520.0, visual_units(brand_clean) * bsz + 68.0))
    bx0, by0, bh = 28.0, 24.0, 72.0
    brand_poly = fr.pts([
        (bx0 + 4, by0 + 2), (bx0 + bw - 14, by0 - 2), (bx0 + bw, by0 + bh * 0.46),
        (bx0 + bw - 10, by0 + bh + 2), (bx0 + 2, by0 + bh + 5), (bx0 + 12, by0 + bh * 0.52),
    ])
    events.append(_shape_event(_poly(fr.pts([(x / fr.sx + 4, y / fr.sy + 5) for x, y in brand_poly])), INK, "6A", layer=3))
    events.append(_shape_event(
        _poly(brand_poly), YELLOW, "00", layer=4, outline=4.5 * u, outline_color="140406"
    ))
    bfx, bfy = fr.p(bx0 + bw / 2, by0 + bh / 2 + 1)
    events.append(_dialogue(
        6, "Brand",
        r"{\an5\pos(" + f"{bfx:.1f},{bfy:.1f}" + r")\fs" + str(max(10, int(round(fr.s(bsz)))))
        + r"\c" + _bgr("140406") + r"\bord0\shad0}" + brand_clean,
    ))
    hsz = 30
    hw = max(244.0, min(460.0, visual_units(handle_clean) * hsz + 48.0))
    hx0, hy0, hh = 30.0, 108.0, 44.0
    handle_poly = fr.pts([
        (hx0, hy0 + 2), (hx0 + hw, hy0), (hx0 + hw - 6, hy0 + hh),
        (hx0 + 5, hy0 + hh - 1), (hx0 - 4, hy0 + hh * 0.5),
    ])
    events.append(_shape_event(_poly(fr.pts([(x / fr.sx + 3, y / fr.sy + 4) for x, y in handle_poly])), INK, "6A", layer=3))
    events.append(_shape_event(
        _poly(handle_poly), BLACK, "00", layer=4, outline=2.4 * u, outline_color=YELLOW
    ))
    hfx, hfy = fr.p(hx0 + hw / 2, hy0 + hh / 2 + 1)
    events.append(_dialogue(
        6, "Brand",
        r"{\an5\pos(" + f"{hfx:.1f},{hfy:.1f}" + r")\fs" + str(max(10, int(round(fr.s(hsz)))))
        + r"\c" + _bgr(YELLOW) + r"\bord0\shad0}" + handle_clean,
    ))

    clean_lines = [_clean_text(ln) for ln in lines if _clean_text(ln)]
    n = len(clean_lines)
    if n:
        area_top, area_bottom = 372.0, 858.0
        row_h = (area_bottom - area_top) / n
        max_units = max(visual_units(ln) for ln in clean_lines)
        fs = int(min(68.0, max(34.0, row_h * 0.52), max(34.0, 930.0 / max(max_units, 1.0))))
        strip_h = min(98.0, max(54.0, row_h - 18.0))
        for i, ln in enumerate(clean_lines):
            cy = area_top + (i + 0.5) * row_h
            units = visual_units(ln)
            strip_w = min(1014.0, max(300.0, units * fs + 112.0))
            strip_colour, text_colour, outline_colour, outline_k, shadow_k = _TREATMENTS[i % len(_TREATMENTS)]
            # drop shadow stroke then coloured brush stroke
            shadow_pts = _brush_points(fr, 540, cy + 6, strip_w + 8, strip_h + 4, seed + i * 31 + 11)
            events.append(_shape_event(_poly(shadow_pts), INK, "62", layer=1))
            main_pts = _brush_points(fr, 540, cy, strip_w, strip_h, seed + i * 31 + 7)
            events.append(_shape_event(
                _poly(main_pts), strip_colour, "00", layer=2, outline=2.2 * u, outline_color="1A0204"
            ))
            # thin extra bristle streak beside one strip edge for a dry-brush feel
            streak_x = 540 - (strip_w / 2.0) - 10 if i % 2 == 0 else 540 + (strip_w / 2.0) + 10
            streak = fr.pts([
                (streak_x - 30, cy - strip_h * 0.16), (streak_x + 34, cy - strip_h * 0.24),
                (streak_x + 22, cy + strip_h * 0.06), (streak_x - 34, cy + strip_h * 0.14),
            ])
            events.append(_shape_event(_poly(streak), strip_colour, "44", layer=2))
            outline = round(max(2.0, round(fr.s(fs) * 0.085, 1)) * outline_k, 1)
            shadow = round(max(1.5, round(fr.s(fs) * 0.055, 1)) * shadow_k, 1)
            tx, ty = fr.p(540, cy - 1.0)
            # No \fsp here: libass skips complex shaping when letter-spacing is
            # non-zero, which breaks Tamil vowel signs into dotted circles.
            text_tags = (
                r"{\an5\pos(" + f"{tx:.1f},{ty:.1f}" + r")\fs" + str(max(10, int(round(fr.s(fs)))))
                + r"\c" + _bgr(text_colour) + r"\3c" + _bgr(outline_colour)
                + r"\bord" + f"{outline:g}" + r"\shad" + f"{shadow:g}" + r"\b1}"
            )
            events.append(_dialogue(5, "Headline", text_tags + ln))
            # sparkle near the start/end of the first/last strips
            if i == 0 or i == n - 1:
                sx = 70.0 if i == 0 else 1008.0
                sy = cy - strip_h * 0.36
                sfx, sfy = fr.p(sx, sy)
                events.append(_shape_event(
                    _poly([(sfx + x * u, sfy + y * u) for x, y in _star_points(0, 0, 13)]), YELLOW, "20", layer=5
                ))
                events.append(_shape_event(
                    _poly([(sfx + 2.5 * u + x * u, sfy + 3 * u + y * u) for x, y in _star_points(0, 0, 8)]),
                    WHITE, "30", layer=5,
                ))

    # yellow bottom rule + red seam at the poster/video boundary
    events.append(_shape_event(_poly(fr.pts([(0, 870), (1080, 866), (1080, 880), (0, 880)])), YELLOW, "00", layer=1))
    events.append(_shape_event(_poly(fr.pts([(0, 862), (1080, 858), (1080, 864), (0, 868)])), RED, "00", layer=1))
    return _ass_doc(styles, [e for e in events if e], width=fr.width, height=fr.height)


def build_brand_ass(
    brand: str = "சவுக்கு வகையறா",
    handle: str = "@SavukkuVagayara",
    duration: float = 60.0,
    width: int = FULL_W,
    height: int = FULL_H,
) -> str:
    """Translucent own-brand watermark overlay for the bottom-right of the video."""
    brand_clean = _clean_text(brand) or "சவுக்கு வகையறா"
    handle_clean = _clean_text(handle) or "@SavukkuVagayara"
    styles = [
        _style_line(
            "Watermark", POSTER_FONT, 38, "&H00FFFFFF", outline_colour="&H00140A14", back_colour="&HFF000000",
            outline=4, shadow=2, alignment=3,
        ),
    ]
    end = max(1.0, float(duration) + 1.0)
    events = [
        _dialogue(0, "Watermark", r"{\an3\pos(1046,1828)\1a&H3A&}" + brand_clean, end=end),
        _dialogue(
            1, "Watermark",
            r"{\an3\pos(1046,1878)\fs34\c" + _bgr(YELLOW) + r"\1a&H16&}" + handle_clean,
            end=end,
        ),
    ]
    return _ass_doc(styles, events, width=width, height=height)


# ---------------------------------------------------------------- FFmpeg work


def _run(cmd: list[str], cwd: str | Path | None = None, timeout: int = 120) -> None:
    try:
        run_cmd(cmd, cwd=str(cwd) if cwd is not None else None, timeout=timeout)
    except CommandError as exc:
        raise PosterError(str(exc)) from exc


def _run_bytes(cmd: list[str], data: bytes | None = None, cwd: str | Path | None = None, timeout: int = 60) -> bytes:
    try:
        proc = subprocess.run(
            cmd, input=data, cwd=str(cwd) if cwd is not None else None,
            capture_output=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PosterError(f"FFmpeg pipe failed: {exc}") from exc
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace")
        raise PosterError(f"FFmpeg pipe failed ({proc.returncode}): {err[-600:]}")
    return proc.stdout or b""


# ------------------------------------------------------------ optional cutout


def _ensure_model(poster_cfg: dict[str, Any] | None = None) -> Path | None:
    """Return the local MODNet ONNX path, downloading it once into cache/models."""
    cfg = poster_cfg or {}
    override = os.environ.get("SHORTS_POSTER_MODEL") or cfg.get("cutout_model_path")
    if override:
        p = Path(str(override)).expanduser()
        try:
            if p.is_file() and p.stat().st_size >= MODEL_MIN_BYTES:
                return p
        except OSError:
            pass
        log.warning("Poster cutout model path is missing or too small: %s", p)
        return None
    if os.environ.get("SHORTS_POSTER_CUTOUT_DOWNLOAD", "1").strip().lower() in ("0", "false", "off", "no"):
        return None
    model = MODEL_CACHE_DIR / MODEL_FILENAME
    try:
        if model.is_file() and model.stat().st_size >= MODEL_MIN_BYTES:
            return model
        model.parent.mkdir(parents=True, exist_ok=True)
        tmp = model.with_suffix(".onnx.part")
        url = str(cfg.get("cutout_model_url") or MODEL_URL)
        log.info("Downloading poster cutout model (%s) to %s", url, model)
        req = urllib.request.Request(url, headers={"User-Agent": "shorts-auto/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp, open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
        if tmp.stat().st_size < MODEL_MIN_BYTES:
            raise PosterError(f"downloaded model is too small ({tmp.stat().st_size} bytes)")
        os.replace(tmp, model)
        return model
    except Exception as exc:
        try:
            tmp = model.with_suffix(".onnx.part")
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        log.warning("Poster cutout model unavailable (%s); using procedural poster only", str(exc)[:180])
        return None


def _fit_size(w: int, h: int, max_w: int, max_h: int) -> tuple[int, int]:
    scale = min(float(max_w) / max(1, w), float(max_h) / max(1, h))
    return max(2, int(round(w * scale))), max(2, int(round(h * scale)))


def _try_make_cutout(
    work: Path,
    source: Path,
    source_offset: float,
    clip_dur: float,
    poster_cfg: dict[str, Any] | None = None,
    max_w: int = 1020,
    max_h: int = 560,
) -> dict[str, Any] | None:
    """Extract the salient speaker from a source frame and matte it locally.

    Returns cutout metadata on success, or ``None`` (with a log line) whenever
    numpy/onnxruntime/the model/source decoding is unavailable.  No exception
    escapes: the caller then keeps the procedural-only poster.
    """
    cfg = poster_cfg or {}
    if os.environ.get("SHORTS_POSTER_CUTOUT", "1").strip().lower() in ("0", "false", "off", "no"):
        return None
    try:
        import numpy as np  # type: ignore
    except Exception as exc:
        log.info("Poster cutout skipped (numpy unavailable: %s)", str(exc)[:120])
        return None
    model = _ensure_model(cfg)
    if model is None:
        return None
    backend: str | None = None
    sess: Any = None
    inp_name = ""
    net: Any = None
    ort_exc: Exception | None = None
    try:
        import onnxruntime as ort  # type: ignore
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        sess = ort.InferenceSession(str(model), sess_options=so, providers=["CPUExecutionProvider"])
        inp_name = sess.get_inputs()[0].name
        backend = "onnxruntime"
    except Exception as exc:
        ort_exc = exc
    if backend is None:
        # Optional local fallback when the onnxruntime wheel cannot load (e.g.
        # missing VC++ runtime on Windows); OpenCV's DNN is only used if present.
        try:
            import cv2  # type: ignore
            net = cv2.dnn.readNetFromONNX(str(model))
            backend = "opencv"
        except Exception as exc:
            log.warning(
                "Poster cutout skipped (onnxruntime/opencv unavailable: %s / %s)",
                str(ort_exc)[:100], str(exc)[:100],
            )
            return None
    try:
        media = probe_media(source)
        src_w, src_h = int(media.get("width") or 0), int(media.get("height") or 0)
    except Exception:
        src_w, src_h = 0, 0
    if src_w <= 0 or src_h <= 0:
        src_w, src_h = 1280, 720
    # 512x512 letterboxed MODNet input geometry
    scale = min(512.0 / src_w, 512.0 / src_h)
    nw, nh = max(2, int(round(src_w * scale))), max(2, int(round(src_h * scale)))
    ox, oy = (512 - nw) // 2, (512 - nh) // 2
    cw, ch = _fit_size(src_w, src_h, max_w, max_h)
    # sample two grounded frames and keep the one with the strongest subject
    local_times: list[float] = []
    for frac in (0.28, 0.58):
        t = max(0.15, min(max(0.15, clip_dur - 0.15), float(clip_dur) * frac))
        if all(abs(t - old) > 0.2 for old in local_times):
            local_times.append(t)
    if not local_times:
        local_times = [min(1.0, max(0.05, clip_dur * 0.4))]
    best: dict[str, Any] | None = None
    try:
        for t in local_times:
            abs_t = float(source_offset) + t
            raw = _run_bytes([
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-ss", f"{abs_t:.3f}", "-i", str(source), "-frames:v", "1",
                "-vf", f"scale={nw}:{nh},pad=512:512:{ox}:{oy}:color=black,format=rgb24",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ], timeout=45)
            need = 512 * 512 * 3
            if len(raw) < need:
                continue
            rgb = np.frombuffer(raw[:need], dtype=np.uint8).reshape(512, 512, 3)
            x = ((rgb.astype(np.float32) / 255.0 - 0.5) / 0.5).transpose(2, 0, 1)[None, ...]
            if backend == "onnxruntime":
                out = sess.run(None, {inp_name: x})[0]
            else:
                net.setInput(np.ascontiguousarray(x))
                out = net.forward()
            alpha = np.clip(np.asarray(out).reshape(512, 512), 0.0, 1.0)
            content = alpha[oy:oy + nh, ox:ox + nw]
            score = float(content.mean()) + 0.25 * float(content[nh // 4: 3 * nh // 4, nw // 4: 3 * nw // 4].mean())
            if best is None or score > best["score"]:
                best = {"t": t, "alpha": content, "score": score}
        if best is None:
            return None
        alpha_u8 = np.clip(best["alpha"] * 255.0, 0, 255).astype(np.uint8)
        _run_bytes([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{nw}x{nh}", "-i", "pipe:0",
            "-frames:v", "1", "-update", "1", "alpha_content.png",
        ], data=np.ascontiguousarray(alpha_u8).tobytes(), cwd=work, timeout=45)
        abs_t = float(source_offset) + float(best["t"])
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{abs_t:.3f}", "-i", str(source), "-frames:v", "1",
            "-vf", f"scale={cw}:{ch}:flags=lanczos", "-update", "1", "frame_cut.png",
        ], cwd=work, timeout=60)
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", "alpha_content.png", "-vf", f"scale={cw}:{ch}:flags=bicubic,format=gray",
            "-frames:v", "1", "-update", "1", "alpha_big.png",
        ], cwd=work, timeout=45)
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", "frame_cut.png", "-i", "alpha_big.png",
            "-filter_complex",
            "[0:v]eq=contrast=1.06:saturation=1.16:brightness=0.014,unsharp=5:5:0.45,format=rgb24[fg];"
            "[1:v]format=gray[m];[fg][m]alphamerge,format=rgba[cut]",
            "-map", "[cut]", "-frames:v", "1", "-update", "1", "cutout.png",
        ], cwd=work, timeout=60)
        if not (work / "cutout.png").is_file() or (work / "cutout.png").stat().st_size < 2000:
            return None
        return {
            "path": "cutout.png",
            "frame_time": round(float(best["t"]), 3),
            "score": round(float(best["score"]), 4),
            "width": cw,
            "height": ch,
        }
    except Exception as exc:
        log.warning("Poster cutout failed (%s); keeping procedural poster", str(exc)[:180])
        return None


# -------------------------------------------------------------- public render


def render_poster(
    work_dir: str | Path,
    source_path: str | Path | None = None,
    source_offset: float = 0.0,
    clip_dur: float = 0.0,
    overlay: dict[str, Any] | None = None,
    style_name: str | None = "arasiyal_poster",
    render_cfg: Any = None,
    fonts_dir: str | None = None,
    output_name: str = "poster.png",
) -> dict[str, Any]:
    """Render ``<work_dir>/poster.png`` (1080 x configured height) and return info."""
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    spec = styles_mod.get_style(style_name or "arasiyal_poster")
    poster_cfg = spec.get("poster") or {}
    if not bool(poster_cfg.get("enabled", False)):
        return {}
    frame_h = int(getattr(render_cfg, "height", None) or (render_cfg.get("height", 1920) if hasattr(render_cfg, "get") else 1920) or 1920)
    height = poster_height(poster_cfg, frame_h)
    width = POSTER_W
    overlay = overlay or {}
    lines = choose_headline_lines(overlay, max_lines=int(poster_cfg.get("max_lines") or 4))
    brand = str(poster_cfg.get("brand") or "சவுக்கு வகையறா")
    handle = str(poster_cfg.get("handle") or "@SavukkuVagayara")
    seed = int(hashlib.sha1(" ".join(lines).encode("utf-8")).hexdigest()[:8], 16)

    # UTF-8 BOM helps libass on Windows builds detect the encoding.
    assmod.write_ass(str(work / "poster_bg.ass"), build_background_ass(width=width, height=height, seed=seed))
    assmod.write_ass(
        str(work / "poster_art.ass"),
        build_poster_ass(lines, brand=brand, handle=handle, width=width, height=height, seed=seed),
    )

    # 1) crimson radial procedural background + vector light/texture layer
    rx, ry = width / 2.0, height * 0.16
    gx, gy = 2 * ((width * 0.48) ** 2), 2 * ((height * 0.30) ** 2)
    geq = (
        "geq="
        f"r='clip(124+108*exp(-((X-{rx:.0f})*(X-{rx:.0f})/{gx:.0f}+(Y-{ry:.0f})*(Y-{ry:.0f})/{gy:.0f}))+16*sin((X+Y)*0.034),0,255)':"
        f"g='clip(9+28*exp(-((X-{rx:.0f})*(X-{rx:.0f})/{gx:.0f}+(Y-{ry:.0f})*(Y-{ry:.0f})/{gy:.0f}))+8*sin((X-Y)*0.03),0,255)':"
        f"b='clip(16+26*exp(-((X-{rx:.0f})*(X-{rx:.0f})/{gx:.0f}+(Y-{ry:.0f})*(Y-{ry:.0f})/{gy:.0f})),0,255)'"
    )
    bg_filter = f"{geq},noise=alls=8:allf=t+u,vignette=angle=PI/4.6,ass=filename=poster_bg.ass"
    if fonts_dir:
        bg_filter += f":fontsdir={fonts_dir}"
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=1:d=1",
        "-vf", bg_filter, "-frames:v", "1", "-update", "1", "base.png",
    ], cwd=work, timeout=120)

    info: dict[str, Any] = {
        "headline": lines,
        "brand": brand,
        "handle": handle,
        "height": height,
        "cutout": False,
    }
    scene_name = "base.png"
    if bool(poster_cfg.get("cutout", True)) and source_path and clip_dur and float(clip_dur) > 0.2:
        cut = _try_make_cutout(
            work, Path(source_path), float(source_offset), float(clip_dur), poster_cfg,
            max_w=width, max_h=max(2, height - 6),
        )
        if cut:
            x = (width - int(cut["width"])) // 2 + int(poster_cfg.get("cutout_x_offset", 18))
            y = int(poster_cfg.get("cutout_y", 0))
            try:
                _run([
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", "base.png", "-i", str(cut["path"]),
                    "-filter_complex",
                    f"[0:v]format=rgb24[bg];[1:v]format=rgba[fg];[bg][fg]overlay=x={x}:y={y}:format=auto,format=rgb24[out]",
                    "-map", "[out]", "-frames:v", "1", "-update", "1", "scene.png",
                ], cwd=work, timeout=60)
                scene_name = "scene.png"
                info["cutout"] = True
                info["cutout_frame_time"] = cut.get("frame_time")
            except PosterError as exc:
                log.warning("Poster cutout composite failed (%s); keeping procedural poster", str(exc)[:150])
        if not info["cutout"]:
            info["cutout_reason"] = "unavailable"

    # 2) front vector/text poster layer (Tamil shaped by libass + bundled font)
    art_filter = "ass=filename=poster_art.ass" + (f":fontsdir={fonts_dir}" if fonts_dir else "")
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", scene_name, "-vf", art_filter, "-frames:v", "1", "-update", "1", output_name,
    ], cwd=work, timeout=120)
    out = work / output_name
    if not out.is_file() or out.stat().st_size < 5000:
        raise PosterError(f"Poster image was not produced ({out})")
    info["path"] = str(out)
    return info
