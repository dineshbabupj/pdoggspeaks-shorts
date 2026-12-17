"""ASS subtitle builders: word-by-word karaoke captions, hook/stat/question cards
and the commentary-intro title card. Burned in by FFmpeg's libass (`ass` filter),
which also shapes Tamil/Indic scripts correctly.
"""
from __future__ import annotations

import re
from typing import Any

from .transcript import Word
from .util import atomic_write_text

W, H = 1080, 1920


def format_ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    cs = int(round(seconds * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def hex_to_ass(color: Any, alpha: int = 0) -> str:
    """'0xFFC107' / '#FFC107' / 0xFFC107 -> '&HAABBGGRR' for ASS."""
    if isinstance(color, int):
        s = f"{color & 0xFFFFFF:06X}"
    else:
        s = str(color or "FFFFFF").strip().lstrip("#")
        if s.lower().startswith("0x"):
            s = s[2:]
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", s):
            s = "FFC107"
    r, g, b = s[0:2], s[2:4], s[4:6]
    return f"&H{alpha:02X}{b.upper()}{g.upper()}{r.upper()}"


def font_for(language: str, render_cfg: Any = None) -> str:
    lang = str(language or "en").split("-")[0].lower()
    if lang in ("ta", "hi", "te", "ml", "kn", "bn", "mr", "gu", "pa", "or", "si"):
        return str(getattr(render_cfg, "get_path", lambda *_: None)("caption_font_tamil", None) or "Noto Sans Tamil") if render_cfg is not None else "Noto Sans Tamil"
    return str(render_cfg.get_path("caption_font_latin", "DejaVu Sans")) if render_cfg is not None else "DejaVu Sans"


def wrap_for_ass(text: str, max_chars: int = 24, max_lines: int = 3) -> str:
    words = str(text or "").split()
    if not words:
        return ""
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = (cur + " " + w).strip()
        if cur and len(cand) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = cand
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" .,;:") + "…"
    return r"\N".join(lines)


def _ass_header(styles: list[str]) -> str:
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {W}\n"
        f"PlayResY: {H}\n"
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
    )


def _style_line(
    name: str,
    font: str,
    size: int,
    primary: str,
    secondary: str,
    outline_colour: str,
    back_colour: str = "&H80000000",
    bold: int = -1,
    border_style: int = 1,
    outline: float = 6,
    shadow: float = 2,
    alignment: int = 2,
    margin_l: int = 80,
    margin_r: int = 80,
    margin_v: int = 0,
    spacing: float = 0,
) -> str:
    return (
        f"Style: {name},{font},{size},{primary},{secondary},{outline_colour},{back_colour},"
        f"{bold},0,0,0,100,100,{spacing},0,{border_style},{outline},{shadow},{alignment},"
        f"{margin_l},{margin_r},{margin_v},1"
    )


CAPTION_MAX_CHARS = 24
CAPTION_MAX_WORDS = 4


def chunk_words(words: list[Word], max_words: int = CAPTION_MAX_WORDS, max_chars: int = CAPTION_MAX_CHARS) -> list[list[Word]]:
    chunks: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        tok = (w.text or "").strip()
        if not tok:
            continue
        gap = w.start - cur[-1].end if cur else 0.0
        cur_len = sum(len(x.text) + 1 for x in cur)
        too_long = bool(cur) and (len(cur) >= max_words or cur_len + len(tok) > max_chars)
        if cur and (gap > 0.65 or too_long):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.?!।॥]$", tok) and len(cur) >= 2:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_captions_ass(
    words: list[Word],
    language: str = "en",
    accent: Any = "0xFFC107",
    margin_v: int = 430,
    font_size: int = 78,
    render_cfg: Any = None,
) -> str:
    """Word-by-word highlighted captions. `words` must already be clip-local."""
    font = font_for(language, render_cfg)
    white = "&H00FFFFFF"
    accent_c = hex_to_ass(accent)
    outline = "&H00120B08"  # near-black navy (BGR)
    styles = [
        _style_line("Caption", font, font_size, accent_c, white, outline, "&H96000000", bold=-1, outline=6, shadow=2, alignment=2, margin_l=70, margin_r=70, margin_v=margin_v),
    ]
    events: list[str] = []
    chunks = chunk_words(words)
    for i, chunk in enumerate(chunks):
        chunk_start = max(0.0, chunk[0].start)
        if i + 1 < len(chunks):
            next_start = max(chunk_start + 0.2, chunks[i + 1][0].start)
        else:
            next_start = max(chunk[-1].end + 0.35, chunk_start + 0.4)
        chunk_end = max(chunk_start + 0.25, next_start)
        parts: list[str] = []
        for j, w in enumerate(chunk):
            if j + 1 < len(chunk):
                seg_end = min(chunk_end, max(w.start + 0.04, chunk[j + 1].start))
            else:
                seg_end = max(w.end, w.start + 0.08)
                seg_end = min(seg_end, chunk_end)
            dur_cs = max(1, int(round((seg_end - w.start) * 100)))
            parts.append(f"{{\\kf{dur_cs}}}{w.text.strip()}")
        txt = r"{\fad(50,40)}" + " ".join(parts)
        events.append(
            f"Dialogue: 0,{format_ass_time(chunk_start)},{format_ass_time(chunk_end)},Caption,,0,0,0,,{txt}"
        )
    return _ass_header(styles) + "\n".join(events) + "\n"


def build_hook_overlay_ass(
    format_name: str,
    overlay: dict[str, Any],
    accent: Any,
    language: str = "en",
    layout: str = "blur_frame",
    duration: float = 2.8,
    render_cfg: Any = None,
) -> str:
    """Hook card (top of frame) for hook_card / stat_card / question_hook."""
    font = font_for(language, render_cfg)
    accent_c = hex_to_ass(accent)
    white = "&H00FFFFFF"
    dark = "&H00101014"
    outline_dark = "&H00140D08"
    top_y = 300 if layout == "blur_frame" else 330
    end = format_ass_time(duration)
    events: list[str] = []

    if format_name == "stat_card":
        stat = str(overlay.get("stat_line") or overlay.get("on_screen_hook") or "").strip()
        lines = wrap_for_ass(stat, max_chars=18, max_lines=3)
        # boxed accent card, dark text on accent background, with a pop-in scale
        styles = [
            _style_line("StatCard", font, 104, dark, dark, accent_c, "&H00000000", bold=-1, border_style=3, outline=26, shadow=0, alignment=8, margin_l=110, margin_r=110, margin_v=110),
        ]
        txt = (
            r"{\an8\pos(540,%d)\fad(120,220)\fscx92\fscy92"
            r"\t(0,160,\fscx104\fscy104)\t(160,300,\fscx100\fscy100)}" % top_y
        ) + lines
        events.append(f"Dialogue: 1,0:00:00.00,{end},StatCard,,0,0,0,,{txt}")
    elif format_name == "question_hook":
        q = str(overlay.get("question_hook") or overlay.get("on_screen_hook") or "").strip()
        lines = wrap_for_ass(q, max_chars=18, max_lines=3)
        styles = [
            _style_line("QuestionCard", font, 88, white, white, "&H002010B0", "&H00000000", bold=-1, border_style=3, outline=24, shadow=0, alignment=8, margin_l=110, margin_r=110, margin_v=110),
        ]
        # accent colour box, white text; deep red/purple-ish default shadow handled by accent override below
        box = accent_c
        style = _style_line("QuestionCard", font, 88, dark, dark, box, "&H00000000", bold=-1, border_style=3, outline=26, shadow=0, alignment=8, margin_l=110, margin_r=110, margin_v=110)
        styles = [style]
        txt = r"{\an8\pos(540,%d)\fad(120,220)\fscx92\fscy92\t(0,160,\fscx104\fscy104)\t(160,300,\fscx100\fscy100)}" % top_y + lines
        events.append(f"Dialogue: 1,0:00:00.00,{end},QuestionCard,,0,0,0,,{txt}")
    else:  # hook_card / fallback
        h = str(overlay.get("on_screen_hook") or overlay.get("spoken_hook") or "").strip()
        lines = wrap_for_ass(h, max_chars=20, max_lines=3)
        styles = [
            _style_line("HookCard", font, 96, white, accent_c, outline_dark, "&H96000000", bold=-1, outline=9, shadow=3, alignment=8, margin_l=80, margin_r=80, margin_v=110),
            _style_line("HookAccent", font, 96, accent_c, accent_c, outline_dark, "&H96000000", bold=-1, outline=9, shadow=3, alignment=8, margin_l=80, margin_r=80, margin_v=110),
        ]
        # first line in accent colour, remaining lines white
        if len(lines.split(r"\N")) >= 1:
            first, _, rest = lines.partition(r"\N")
            body = f"{{\\c{accent_c}}}{first}{{\\c{white}}}" + (r"\N" + rest if rest else "")
        else:
            body = lines
        txt = r"{\an8\pos(540,%d)\fad(120,220)\fscx94\fscy94\t(0,160,\fscx104\fscy104)\t(160,300,\fscx100\fscy100)}" % top_y + body
        events.append(f"Dialogue: 1,0:00:00.00,{end},HookCard,,0,0,0,,{txt}")
    return _ass_header(styles) + "\n".join(events) + "\n"


def build_intro_ass(
    commentary: str,
    on_screen: str,
    brand: str,
    accent: Any,
    duration: float,
    language: str = "en",
    render_cfg: Any = None,
) -> str:
    """Commentary-intro card over a gradient background (drawn by FFmpeg).

    `brand` is shown at the top; `on_screen` is a short tag at the bottom
    (pass plain text - ASS fonts lack reliable glyphs for symbols like U+25B6).
    """
    font = font_for(language, render_cfg)
    accent_c = hex_to_ass(accent)
    white = "&H00FFFFFF"
    dark_outline = "&H00140D08"
    styles = [
        _style_line("IntroBrand", font, 54, accent_c, accent_c, dark_outline, "&H00000000", bold=-1, outline=3, shadow=0, alignment=8, margin_l=80, margin_r=80, margin_v=150, spacing=4),
        _style_line("IntroText", font, 92, white, white, dark_outline, "&H00000000", bold=-1, outline=7, shadow=2, alignment=5, margin_l=90, margin_r=90, margin_v=0),
        _style_line("IntroTag", font, 46, white, white, dark_outline, "&H00000000", bold=0, outline=3, shadow=0, alignment=2, margin_l=80, margin_r=80, margin_v=230),
    ]
    body = wrap_for_ass(commentary, max_chars=20, max_lines=6)
    end = format_ass_time(max(0.5, duration - 0.05))
    events = [
        f"Dialogue: 1,0:00:00.00,{end},IntroBrand,,0,0,0,,{{\\an8\\pos(540,190)\\fad(150,100)}}{brand}",
        f"Dialogue: 2,0:00:00.20,{end},IntroText,,0,0,0,,{{\\an5\\pos(540,930)\\fad(180,150)\\fscx92\\fscy92\\t(200,450,\\fscx100\\fscy100)}}{body}",
        f"Dialogue: 1,0:00:00.35,{end},IntroTag,,0,0,0,,{{\\an2\\pos(540,1690)\\fad(200,100)}}{on_screen[:60]}",
    ]
    return _ass_header(styles) + "\n".join(events) + "\n"


def write_ass(path: str, content: str) -> str:
    # UTF-8 BOM helps libass on Windows builds detect the encoding.
    atomic_write_text(path, "\ufeff" + content)
    return path
