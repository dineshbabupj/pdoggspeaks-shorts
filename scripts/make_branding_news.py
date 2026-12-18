#!/usr/bin/env python3
"""Generate the Dinesh (Savukku Media clips) brand set from pure PIL graphics.

Outputs (all deterministic, no AI generation):
  avatar.png     800x800   circular-crop-safe monogram (D + amber play)
  banner.png     2560x1440 YouTube banner with every key element inside the
                          1546x423 TV/desktop safe area (x 507..2053, y 508..931)
  watermark.png  150x150   RGBA transparent-corner video watermark (<= 1 MB)

Design: ink-navy news backdrop with breaking-red and amber accents, a bold
"D" play monogram, English + Tamil taglines and the channel handle. The old
handle @dineshbabu-l8k was replaced with the clean brand handle
@DineshTamilNews.

Usage:
  python scripts/make_branding_news.py [--out output/branding_dinesh]
      [--title DINESH] [--handle DineshTamilNews]
"""
from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

INK = (8, 13, 27)
INK_2 = (18, 28, 54)
RED = (230, 57, 70)
AMBER = (255, 193, 7)
WHITE = (247, 249, 252)
MUTED = (178, 190, 214)
CYAN = (0, 209, 255)

# Windows fonts first, then common Linux equivalents (so the script also runs
# on the cloud machine), then DejaVu as a last-resort Latin fallback.
FONT_BLACK = [
    r"C:\Windows\Fonts\ariblk.ttf",
    "/usr/share/fonts/truetype/msttcorefonts/ariblk.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_BOLD = [
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/msttcorefonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_TAMIL = [
    r"C:\Windows\Fonts\NirmalaB.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansTamil-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansTamilUI-Bold.ttf",
    "/usr/share/fonts/truetype/lohit-tamil/Lohit-Tamil.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

BANNER_W, BANNER_H = 2560, 1440
SAFE_W, SAFE_H = 1546, 423
AVATAR_SIZE = 800
WATERMARK_SIZE = 150
DEFAULT_HANDLE = "DineshTamilNews"


def font(paths: list[str] | str, size: int) -> ImageFont.FreeTypeFont:
    if isinstance(paths, str):
        paths = [paths]
    for candidate in paths:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    w, h = size
    img = Image.new("RGB", (w, h), top)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        d.line((0, y, w, y), fill=c)
    return img


def glow(img: Image.Image, center: tuple[int, int], radius: int, color: tuple[int, int, int], alpha: int) -> Image.Image:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = center
    d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=color + (alpha,))
    layer = layer.filter(ImageFilter.GaussianBlur(max(1, radius // 3)))
    return Image.alpha_composite(img.convert("RGBA"), layer)


def spaced_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, fnt, fill, spacing: float = 0.0, anchor: str = "la") -> float:
    widths = [draw.textlength(ch, font=fnt) for ch in text]
    total = sum(widths) + spacing * max(0, len(text) - 1)
    x, y = xy
    if anchor in ("ma", "mm"):
        x -= total / 2
    glyph_anchor = "lm" if anchor in ("lm", "mm") else "la"
    for ch, w in zip(text, widths):
        draw.text((x, y), ch, font=fnt, fill=fill, anchor=glyph_anchor)
        x += w + spacing
    return total


def spaced_width(draw: ImageDraw.ImageDraw, text: str, fnt, spacing: float = 0.0) -> float:
    widths = [draw.textlength(ch, font=fnt) for ch in text]
    return sum(widths) + spacing * max(0, len(text) - 1)


def fit_font(draw: ImageDraw.ImageDraw, text: str, paths: list[str], start_size: int, max_width: float, min_size: int = 12):
    """Largest font <= start_size whose rendered width fits max_width."""
    size = start_size
    while size > min_size:
        f = font(paths, size)
        if draw.textlength(text, font=f) <= max_width:
            return f
        size -= 2
    return font(paths, min_size)


def draw_monogram(draw: ImageDraw.ImageDraw, cx: float, cy: float, size: float) -> None:
    """Bold white 'D' with an amber play triangle inside its bowl."""
    f = font(FONT_BLACK, int(size))
    bbox = draw.textbbox((0, 0), "D", font=f)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = cx - tw / 2 - bbox[0]
    y = cy - th / 2 - bbox[1]
    # subtle shadow
    draw.text((x + size * 0.018, y + size * 0.02), "D", font=f, fill=(0, 0, 0, 110))
    draw.text((x, y), "D", font=f, fill=WHITE)
    # play triangle sits in the counter (hole) of the D
    hole_cx = cx + tw * 0.14
    tri = size * 0.105
    draw.polygon(
        [(hole_cx - tri * 0.62, cy - tri), (hole_cx - tri * 0.62, cy + tri), (hole_cx + tri * 0.95, cy)],
        fill=AMBER,
    )


def make_avatar(size: int = AVATAR_SIZE) -> Image.Image:
    """800x800 circular-crop-safe avatar (bold D + amber play + NEWS CLIPS pill)."""
    s = 2
    W = size * s
    img = gradient((W, W), INK, INK_2).convert("RGBA")
    img = glow(img, (int(W * 0.86), int(W * 0.12)), int(W * 0.55), RED, 120)
    img = glow(img, (int(W * 0.10), int(W * 0.98)), int(W * 0.50), AMBER, 60)

    overlay = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # diagonal breaking-news ribbons (kept near edges, outside the circular crop)
    od.polygon([(int(W * 0.70), 0), (W, 0), (W, int(W * 0.14)), (int(W * 0.56), 0)], fill=RED + (235,))
    od.polygon([(0, int(W * 0.88)), (0, W), (int(W * 0.16), W), (int(W * 0.30), int(W * 0.92))], fill=AMBER + (225,))
    for i in range(4):
        r = int(W * (0.62 + i * 0.075))
        od.arc((W // 2 - r, W // 2 - r, W // 2 + r, W // 2 + r), start=200, end=320, fill=WHITE + (22,), width=max(2, int(W * 0.006)))
    img = Image.alpha_composite(img, overlay)

    d = ImageDraw.Draw(img)
    ring = int(W * 0.435)
    d.ellipse((W // 2 - ring, W // 2 - ring, W // 2 + ring, W // 2 + ring), outline=(255, 255, 255, 36), width=int(W * 0.008))

    draw_monogram(d, W * 0.5, W * 0.455, W * 0.50)

    # bottom label: red pill "NEWS CLIPS"
    pill_w, pill_h = int(W * 0.47), int(W * 0.088)
    px, py = (W - pill_w) // 2, int(W * 0.745)
    d.rounded_rectangle((px, py, px + pill_w, py + pill_h), radius=pill_h // 2, fill=RED)
    f_lab = font(FONT_BOLD, int(W * 0.052))
    label = "NEWS CLIPS"
    lab_w = spaced_width(d, label, f_lab, spacing=W * 0.008)
    spaced_text(d, ((W - lab_w) / 2 + W * 0.004, py + pill_h / 2), label, f_lab, WHITE, spacing=W * 0.008, anchor="lm")

    return img.convert("RGB").resize((size, size), Image.LANCZOS)


def make_banner(
    w: int = BANNER_W,
    h: int = BANNER_H,
    title: str = "DINESH",
    handle: str = DEFAULT_HANDLE,
) -> Image.Image:
    """2560x1440 banner; all key content stays inside the 1546x423 safe area."""
    img = gradient((w, h), INK, INK_2).convert("RGBA")
    img = glow(img, (int(w * 0.08), int(h * 0.10)), 660, RED, 100)
    img = glow(img, (int(w * 0.94), int(h * 0.94)), 720, AMBER, 60)
    img = glow(img, (int(w * 0.55), int(h * 0.50)), 640, CYAN, 24)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # diagonal texture across the outer (non-safe) areas
    for i in range(-8, 34):
        x = i * 120
        od.line((x, h, x + 780, 0), fill=(255, 255, 255, 7), width=28)
    # outer corner accent wedges (decorative only, outside the safe area)
    od.polygon([(0, h), (0, h - 300), (560, h)], fill=RED + (220,))
    od.polygon([(0, h), (0, h - 140), (270, h)], fill=AMBER + (235,))
    od.polygon([(w, 0), (w - 560, 0), (w, 300)], fill=AMBER + (215,))
    od.polygon([(w, 0), (w - 260, 0), (w, 130)], fill=RED + (230,))
    # broadcast dot grids only in the left/right margins outside the safe area
    for x0, x1 in ((70, 460), (2100, 2490)):
        for gx in range(x0, x1, 44):
            for gy in range(560, 900, 44):
                od.ellipse((gx - 4, gy - 4, gx + 4, gy + 4), fill=(255, 255, 255, 34))
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    # Safe area (centered): 1546x423 on a 2560x1440 canvas.
    safe_x = (w - SAFE_W) // 2
    safe_y = (h - SAFE_H) // 2
    safe_right = safe_x + SAFE_W
    safe_bottom = safe_y + SAFE_H
    cy = safe_y + SAFE_H // 2

    # --- emblem on the left of the safe area ---
    ex = safe_x + 138
    er = 126
    d.ellipse((ex - er, cy - er, ex + er, cy + er), fill=INK, outline=AMBER, width=7)
    d.ellipse((ex - er + 14, cy - er + 14, ex + er - 14, cy + er - 14), outline=(255, 255, 255, 45), width=3)
    emb = Image.new("RGBA", (er * 2, er * 2), (0, 0, 0, 0))
    ed = ImageDraw.Draw(emb)
    draw_monogram(ed, er, er * 0.93, er * 0.86)
    mask = Image.new("L", (er * 2, er * 2), 0)
    ImageDraw.Draw(mask).ellipse((10, 10, er * 2 - 10, er * 2 - 10), fill=255)
    img.paste(emb, (ex - er, cy - er), Image.composite(emb.split()[3], Image.new("L", emb.size, 0), mask))
    d = ImageDraw.Draw(img)

    # --- text block inside the safe area ---
    tx = safe_x + 318
    max_text_w = safe_right - 44 - tx
    max_text_x = safe_right - 44

    # Row 1: red pill "SAVUKKU MEDIA NETWORK" + amber-outline "SHORTS" chip
    f_pill = font(FONT_BOLD, 29)
    pill_txt = "SAVUKKU MEDIA NETWORK"
    pill_sp = 3.4
    pw = spaced_width(d, pill_txt, f_pill, pill_sp) + 50
    ph = 50
    top = safe_y + 36
    d.rounded_rectangle((tx, top, tx + pw, top + ph), radius=9, fill=RED)
    spaced_text(d, (tx + 25, top + ph / 2), pill_txt, f_pill, WHITE, spacing=pill_sp, anchor="lm")
    f_tag = font(FONT_BOLD, 24)
    tag_txt = "SHORTS"
    tw = spaced_width(d, tag_txt, f_tag, 2.8) + 30
    tag_x = tx + pw + 14
    d.rounded_rectangle((tag_x, top, tag_x + tw, top + ph), radius=9, outline=AMBER, width=3)
    spaced_text(d, (tag_x + 15, top + ph / 2), tag_txt, f_tag, AMBER, spacing=2.8, anchor="lm")

    # Row 2: big channel title
    title = title.strip().upper()
    title_size = 138
    f_title = fit_font(d, title, FONT_BLACK, title_size, max_text_w)
    title_top = top + ph + 14
    bbox = d.textbbox((0, 0), title, font=f_title)
    d.text((tx - bbox[0], title_top - bbox[1]), title, font=f_title, fill=WHITE)
    title_h = bbox[3] - bbox[1]
    ul_y = title_top + title_h + 12
    d.rounded_rectangle((tx, ul_y, tx + 220, ul_y + 9), radius=4, fill=AMBER)
    d.rounded_rectangle((tx + 232, ul_y, tx + 288, ul_y + 9), radius=4, fill=RED)

    # Row 3: English + Tamil taglines (auto-fit so nothing crosses the safe area)
    line1 = "Savukku Shankar | Tamil news & politics in 60 seconds"
    line2 = "சவுக்கு மீடியா நெட்வொர்க் | 60 வினாடிகளில் செய்திகள்"
    y1 = ul_y + 28
    f_l1 = fit_font(d, line1, FONT_BOLD, 36, max_text_w)
    d.text((tx, y1), line1, font=f_l1, fill=WHITE)
    y2 = y1 + 46
    f_l2 = fit_font(d, line2, FONT_TAMIL, 35, max_text_w)
    d.text((tx, y2), line2, font=f_l2, fill=AMBER)

    # Row 4: handle inside the safe area
    handle_txt = "youtube.com/@" + handle.strip().lstrip("@")
    y3 = y2 + 50
    f_h = fit_font(d, handle_txt, FONT_BOLD, 27, max_text_w)
    hw = spaced_width(d, handle_txt, f_h, 1.2)
    d.rounded_rectangle((tx, y3 - 2, tx + hw + 36, y3 + 42), radius=22, fill=(22, 34, 64), outline=(120, 136, 172), width=2)
    spaced_text(d, (tx + 18, y3 + 20), handle_txt, f_h, WHITE, spacing=1.2, anchor="lm")

    # Subtle corner labels OUTSIDE the safe area are intentionally omitted:
    # mobile/TV crops only keep the 1546x423 window above.
    _ = safe_bottom
    return img.convert("RGB")


def make_watermark(size: int = WATERMARK_SIZE) -> Image.Image:
    """150x150 RGBA watermark: transparent corners, circular ink badge with a bold D + amber play.

    No tiny lettering: YouTube renders the watermark at roughly 40-50 px in the
    player corner, so only the high-contrast monogram survives the downscale.
    """
    s = 6
    W = size * s
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = int(W * 0.035)
    # solid circular badge with a thick amber ring (also clear on light videos)
    d.ellipse((pad, pad, W - pad, W - pad), fill=INK + (252,))
    ring_w = int(W * 0.052)
    d.ellipse((pad, pad, W - pad, W - pad), outline=AMBER + (255,), width=ring_w)
    inner_pad = pad + ring_w + int(W * 0.024)
    d.ellipse((inner_pad, inner_pad, W - inner_pad, W - inner_pad), outline=WHITE + (70,), width=max(2, int(W * 0.014)))

    draw_monogram(d, W * 0.50, W * 0.50, W * 0.60)
    return img.resize((size, size), Image.LANCZOS)


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate the Dinesh news-clips channel avatar + banner + watermark")
    ap.add_argument("--out", default="output/branding_dinesh")
    ap.add_argument("--title", default="DINESH")
    ap.add_argument("--handle", default=DEFAULT_HANDLE, help="YouTube handle without @ (default: DineshTamilNews)")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    avatar = make_avatar(AVATAR_SIZE)
    avatar.save(out / "avatar.png", optimize=True)
    banner = make_banner(BANNER_W, BANNER_H, args.title, args.handle)
    banner.save(out / "banner.png", optimize=True)
    watermark = make_watermark(WATERMARK_SIZE)
    watermark.save(out / "watermark.png", optimize=True)

    print(f"Wrote {out / 'avatar.png'} ({avatar.size[0]}x{avatar.size[1]}, {(out / 'avatar.png').stat().st_size} bytes)")
    print(f"Wrote {out / 'banner.png'} ({banner.size[0]}x{banner.size[1]}, {(out / 'banner.png').stat().st_size} bytes)")
    print(f"Wrote {out / 'watermark.png'} ({watermark.size[0]}x{watermark.size[1]}, {(out / 'watermark.png').stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
