"""ASS subtitle builders: word-by-word karaoke captions, hook/stat/question cards
and the commentary-intro title card. Burned in by FFmpeg's libass (`ass` filter),
which also shapes Tamil/Indic scripts correctly.

Edit styles (`shorts_auto/styles/`) control caption font/size/colours/position and
add optional overlays (headline strip, pull-quote card, speaker arrow, stickers).
The default ``news_clean`` style reproduces the original output exactly.
"""
from __future__ import annotations

import re
from typing import Any

from . import styles as styles_mod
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
        s = str(color or "FFC107").strip().lstrip("#").strip()
        if s.lower().startswith("0x"):
            s = s[2:]
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", s):
            s = "FFC107"
    r, g, b = s[0:2], s[2:4], s[4:6]
    return f"&H{alpha:02X}{b.upper()}{g.upper()}{r.upper()}"


def font_for(language: str, render_cfg: Any = None) -> str:
    lang = str(language or "en").split("-")[0].lower()
    if lang in styles_mod.INDIC_LANGUAGES:
        return str(render_cfg.get_path("caption_font_tamil", "Noto Sans Tamil") or "Noto Sans Tamil") if render_cfg is not None else "Noto Sans Tamil"
    return str(render_cfg.get_path("caption_font_latin", "DejaVu Sans")) if render_cfg is not None else "DejaVu Sans"


def _style_font(style: str | None, language: str, render_cfg: Any, section: str = "caption") -> str:
    default_font = font_for(language, render_cfg)
    return styles_mod.font_for_style(style, language, render_cfg, default_font, section=section)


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
    style: str | None = None,
) -> str:
    """Word-by-word highlighted captions. `words` must already be clip-local.

    ``style`` selects a template from ``shorts_auto.styles``; the default
    ``news_clean`` reproduces the original caption style exactly.
    """
    spec = styles_mod.get_style(style)
    cap = spec.get("caption") or {}
    font = _style_font(style, language, render_cfg, section="caption")
    white = "&H00FFFFFF"
    accent_c = hex_to_ass(accent)
    primary = str(cap.get("primary") or accent_c)
    secondary = str(cap.get("secondary") or white)
    outline = str(cap.get("outline_colour") or "&H00120B08")
    back = str(cap.get("back_colour") or "&H96000000")
    styles = [
        _style_line(
            "Caption",
            font,
            font_size,
            primary,
            secondary,
            outline,
            back,
            bold=int(cap.get("bold", -1)),
            outline=cap.get("outline", 6),
            shadow=cap.get("shadow", 2),
            alignment=2,
            margin_l=int(cap.get("margin_l", 70)),
            margin_r=int(cap.get("margin_r", 70)),
            margin_v=margin_v,
        ),
    ]
    events: list[str] = []
    chunks = chunk_words(
        words,
        max_words=int(cap.get("max_words", CAPTION_MAX_WORDS)),
        max_chars=int(cap.get("max_chars", CAPTION_MAX_CHARS)),
    )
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
    style: str | None = None,
) -> str:
    """Hook card (top of frame) for hook_card / stat_card / question_hook."""
    font = _style_font(style, language, render_cfg, section="caption")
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
    style: str | None = None,
) -> str:
    """Commentary-intro card over a gradient background (drawn by FFmpeg).

    `brand` is shown at the top; `on_screen` is a short tag at the bottom
    (pass plain text - ASS fonts lack reliable glyphs for symbols like U+25B6).
    """
    font = _style_font(style, language, render_cfg, section="caption")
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


# ---------------------------------------------------------------- style overlays

def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _overlay_text(overlay: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = _clean(overlay.get(key))
        if val:
            return val
    return ""


def build_extras_ass(
    style: str | None,
    overlay: dict[str, Any],
    accent: Any,
    language: str = "en",
    render_cfg: Any = None,
    duration: float = 14.0,
    layout: str = "blur_frame",
    shots: list[dict[str, float]] | None = None,
) -> str:
    """Style-specific overlays: top headline strip, pull-quote card, speaker arrow
    and emoji-style vector stickers. Returns "" for news_clean / no overlays.

    Shapes are ASS vector drawings (`\\p1`), so no emoji font or image assets are
    needed and nothing is copied from any third-party channel.
    """
    spec = styles_mod.get_style(style)
    ov = spec.get("overlays") or {}
    hs = spec.get("headline_strip") or {}
    if not (hs.get("enabled") or ov.get("arrow") or ov.get("stickers") or ov.get("pull_quote")):
        return ""
    duration = max(0.5, float(duration))
    font = _style_font(style, language, render_cfg, section="caption")
    accent_c = hex_to_ass(accent)
    white = "&H00FFFFFF"
    dark = "&H00101010"
    styles: list[str] = []
    events: list[str] = []

    # 1) Top headline strip (dark bold text in a bright box)
    if hs.get("enabled"):
        hfont = _style_font(style, language, render_cfg, section="headline_strip")
        size = int(hs.get("font_size", 60) or 60)
        y = int(hs.get("y", 150) or 150)
        box = str(hs.get("box_colour") or "&H0000D4FF")
        text_c = str(hs.get("text_colour") or dark)
        outline = hs.get("outline", 16)
        styles.append(_style_line(
            "HeadlineStrip", hfont, size, text_c, text_c, box, "&H00000000",
            bold=-1, border_style=3, outline=outline, shadow=0, alignment=8,
            margin_l=80, margin_r=80, margin_v=y,
        ))
        source = str(hs.get("source") or "on_screen_hook")
        keys = (source, "on_screen_hook", "stat_line", "question_hook", "spoken_hook")
        text = _overlay_text(overlay, tuple(dict.fromkeys(keys)))
        lines = wrap_for_ass(text, max_chars=int(hs.get("max_chars", 22) or 22), max_lines=int(hs.get("max_lines", 2) or 2))
        if lines:
            end = format_ass_time(duration)
            txt = (
                f"{{\\an8\\pos(540,{y})\\fad(100,120)\\fscx90\\fscy90"
                r"\t(0,160,\fscx104\fscy104)\t(160,300,\fscx100\fscy100)}" + lines
            )
            events.append(f"Dialogue: 2,0:00:00.00,{end},HeadlineStrip,,0,0,0,,{txt}")

    # 2) Pull-quote card at the start
    if ov.get("pull_quote"):
        quote = _overlay_text(overlay, ("pull_quote", "quote", "on_screen_hook", "spoken_hook"))
        lines = wrap_for_ass(quote, max_chars=24, max_lines=4)
        if lines:
            styles.append(_style_line(
                "PullQuote", font, 58, white, white, dark, "&H96000000",
                bold=-1, border_style=3, outline=18, shadow=0, alignment=8,
                margin_l=120, margin_r=120, margin_v=300,
            ))
            end = format_ass_time(min(3.4, duration))
            txt = (
                r"{\an8\pos(540,300)\fad(140,220)\fscx92\fscy92"
                r"\t(0,180,\fscx104\fscy104)\t(180,340,\fscx100\fscy100)}"
                + r"{\c&H0000E6FF&}“" + r"{\c&H00FFFFFF&}" + lines
                + r"{\c&H0000E6FF&}”"
            )
            events.append(f"Dialogue: 2,0:00:00.05,{end},PullQuote,,0,0,0,,{txt}")

    # 3) Red speaker arrow (vector arrow pointing right toward centre frame)
    if ov.get("arrow"):
        styles.append(_style_line(
            "ArrowAccent", font, 100, "&H000000FF", "&H000000FF", dark, "&H00000000",
            bold=-1, border_style=1, outline=4, shadow=0, alignment=7, margin_l=0, margin_r=0, margin_v=0,
        ))
        end = format_ass_time(max(0.6, min(5.0, duration)))
        arrow = "m 0 35 l 140 35 l 140 0 l 230 65 l 140 130 l 140 95 l 0 95"
        txt = (
            r"{\an7\pos(70,560)\p1\fad(120,200)\fscx84\fscy84"
            r"\t(0,260,\fscx96\fscy96)\t(260,520,\fscx88\fscy88)}" + arrow + r"{\p0}"
        )
        events.append(f"Dialogue: 2,0:00:00.10,{end},ArrowAccent,,0,0,0,,{txt}")

    # 4) Emoji-style vector stickers (sparkle + lightning bolt), one pair per shot
    if ov.get("stickers"):
        styles.extend([
            _style_line("StickerSpark", font, 100, "&H0000E6FF", "&H0000E6FF", dark, "&H00000000",
                        bold=-1, border_style=1, outline=3, shadow=0, alignment=7, margin_l=0, margin_r=0, margin_v=0),
            _style_line("StickerBolt", font, 100, "&H000000FF", "&H000000FF", white, "&H00000000",
                        bold=-1, border_style=1, outline=3, shadow=0, alignment=7, margin_l=0, margin_r=0, margin_v=0),
        ])
        sparkle = "m 50 0 l 62 38 l 100 50 l 62 62 l 50 100 l 38 62 l 0 50 l 38 38"
        bolt = "m 62 0 l 10 62 l 44 62 l 26 112 l 84 46 l 50 46 l 70 0"
        plan = shots or [{"start": 0.0, "end": min(duration, 3.0)}]
        for idx, sh in enumerate(plan):
            s = max(0.0, float(sh.get("start", 0.0)))
            e = min(duration, float(sh.get("end", duration)))
            if e - s < 0.25:
                continue
            left = idx % 2 == 0
            sx, sy = (66, 28) if left else (902, 34)
            bx, by = (900, 40) if left else (70, 30)
            t0, t1 = format_ass_time(s), format_ass_time(e)
            sp = (
                f"{{\\an7\\pos({sx},{sy})\\p1\\fad(80,100)\\fscx0\\fscy0"
                r"\t(0,160,\fscx78\fscy78)\t(160,320,\fscx62\fscy62)}" + sparkle + r"{\p0}"
            )
            bl = (
                f"{{\\an7\\pos({bx},{by})\\p1\\fad(80,100)\\fscx0\\fscy0"
                r"\t(0,180,\fscx70\fscy70)\t(180,360,\fscx58\fscy58)}" + bolt + r"{\p0}"
            )
            events.append(f"Dialogue: 3,{t0},{t1},StickerSpark,,0,0,0,,{sp}")
            events.append(f"Dialogue: 3,{t0},{t1},StickerBolt,,0,0,0,,{bl}")

    if not events:
        return ""
    return _ass_header(styles) + "\n".join(events) + "\n"


def write_ass(path: str, content: str) -> str:
    # UTF-8 BOM helps libass on Windows builds detect the encoding.
    atomic_write_text(path, "\ufeff" + content)
    return path
