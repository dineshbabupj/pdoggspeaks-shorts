#!/usr/bin/env python3
"""Generate the Dinesh (Savukku Media clips) avatar (800x800) and banner (2048x1152).

Pure PIL graphics: ink-navy news backdrop with breaking-red and amber accents,
a bold "D" play monogram, and English + Tamil taglines. Everything important
sits inside YouTube's circular avatar crop and the 1235x338 banner safe area.

Usage:
  python scripts/make_branding_news.py [--out output/branding_dinesh] [--title DINESH]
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

FONT_BLACK = r"C:\Windows\Fonts\ariblk.ttf"
FONT_BOLD = r"C:\Windows\Fonts\arialbd.ttf"
FONT_SEMI = r"C:\Windows\Fonts\seguisb.ttf"
FONT_TAMIL = r"C:\Windows\Fonts\NirmalaB.ttf"
FONT_FALLBACK = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    for candidate in (path, FONT_FALLBACK):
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
    layer = layer.filter(ImageFilter.GaussianBlur(radius // 3))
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


def make_avatar(size: int = 800) -> Image.Image:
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
    # faint broadcast arcs
    for i in range(4):
        r = int(W * (0.62 + i * 0.075))
        od.arc((W // 2 - r, W // 2 - r, W // 2 + r, W // 2 + r), start=200, end=320, fill=WHITE + (22,), width=max(2, int(W * 0.006)))
    img = Image.alpha_composite(img, overlay)

    d = ImageDraw.Draw(img)
    # outer ring hint inside circular safe zone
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

    out = img.convert("RGB").resize((size, size), Image.LANCZOS)
    return out


def make_banner(w: int = 2048, h: int = 1152, title: str = "DINESH") -> Image.Image:
    img = gradient((w, h), INK, INK_2).convert("RGBA")
    img = glow(img, (int(w * 0.10), int(h * 0.12)), 520, RED, 95)
    img = glow(img, (int(w * 0.92), int(h * 0.92)), 560, AMBER, 55)
    img = glow(img, (int(w * 0.55), int(h * 0.50)), 520, CYAN, 26)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # diagonal stripes across the outer (non-safe) areas
    for i in range(-8, 26):
        x = i * 120
        od.line((x, h, x + 620, 0), fill=(255, 255, 255, 8), width=26)
    # corner accent wedges
    od.polygon([(0, h), (0, h - 190), (430, h)], fill=RED + (225,))
    od.polygon([(0, h), (0, h - 92), (210, h)], fill=AMBER + (235,))
    od.polygon([(w, 0), (w - 430, 0), (w, 210)], fill=AMBER + (225,))
    od.polygon([(w, 0), (w - 205, 0), (w, 105)], fill=RED + (235,))
    # small dot grid (broadcast texture) on the left/right
    for gx in range(60, 390, 42):
        for gy in range(150, h - 120, 42):
            od.ellipse((gx - 4, gy - 4, gx + 4, gy + 4), fill=(255, 255, 255, 42))
    for gx in range(1660, 2000, 42):
        for gy in range(150, h - 120, 42):
            od.ellipse((gx - 4, gy - 4, gx + 4, gy + 4), fill=(255, 255, 255, 42))
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    # --- safe area: 1235x338 centered -> x 406..1641, y 407..745
    cy = h // 2
    # circular emblem on the left of the text block
    ex, er = 578, 148
    d.ellipse((ex - er, cy - er, ex + er, cy + er), fill=INK, outline=AMBER, width=8)
    d.ellipse((ex - er + 16, cy - er + 16, ex + er - 16, cy + er - 16), outline=(255, 255, 255, 45), width=3)
    # crop monogram inside the circle using an offscreen layer
    emb = Image.new("RGBA", (er * 2, er * 2), (0, 0, 0, 0))
    ed = ImageDraw.Draw(emb)
    draw_monogram(ed, er, er * 0.92, er * 0.86)
    mask = Image.new("L", (er * 2, er * 2), 0)
    ImageDraw.Draw(mask).ellipse((12, 12, er * 2 - 12, er * 2 - 12), fill=255)
    img.paste(emb, (ex - er, cy - er), Image.composite(emb.split()[3], Image.new("L", emb.size, 0), mask))
    d = ImageDraw.Draw(img)

    tx = 770
    # pill: SAVUKKU MEDIA NETWORK
    f_pill = font(FONT_BOLD, 31)
    pill_txt = "SAVUKKU MEDIA NETWORK"
    pill_sp = 4.0
    pw = spaced_width(d, pill_txt, f_pill, pill_sp) + 56
    ph = 58
    top = cy - 168
    d.rounded_rectangle((tx, top, tx + pw, top + ph), radius=10, fill=RED)
    spaced_text(d, (tx + 28, top + ph / 2), pill_txt, f_pill, WHITE, spacing=pill_sp, anchor="lm")
    # small "SHORTS" tag next to the pill
    f_tag = font(FONT_BOLD, 26)
    tag_txt = "SHORTS"
    tw = spaced_width(d, tag_txt, f_tag, 3.0) + 34
    d.rounded_rectangle((tx + pw + 16, top, tx + pw + 16 + tw, top + ph), radius=10, outline=AMBER, width=3)
    spaced_text(d, (tx + pw + 16 + 17, top + ph / 2), tag_txt, f_tag, AMBER, spacing=3.0, anchor="lm")

    # big channel title
    f_title = font(FONT_BLACK, 156)
    title = title.strip().upper()
    t_top = top + ph + 4
    bbox = d.textbbox((0, 0), title, font=f_title)
    d.text((tx - bbox[0] - 6, t_top - bbox[1] + 2), title, font=f_title, fill=WHITE)
    title_h = bbox[3] - bbox[1]
    # amber underline accent under the title
    ul_y = t_top + title_h + 16
    d.rounded_rectangle((tx, ul_y, tx + 228, ul_y + 10), radius=5, fill=AMBER)
    d.rounded_rectangle((tx + 240, ul_y, tx + 300, ul_y + 10), radius=5, fill=RED)

    # English tagline + Tamil tagline
    f_tag_en = font(FONT_BOLD, 39)
    f_tag_ta = font(FONT_TAMIL, 39)
    line1 = "Tamil news & politics in under 60 seconds"
    d.text((tx, ul_y + 34), line1, font=f_tag_en, fill=WHITE)
    line2 = "சவுக்கு மீடியாவின் செய்தி க்ளிப்ஸ்"
    d.text((tx, ul_y + 90), line2, font=f_tag_ta, fill=AMBER)

    # below safe area (visible on desktop/TV): youtube handle hint, kept subtle
    f_small = font(FONT_BOLD, 34)
    handle = "youtube.com/@dineshbabu-l8k"
    hw = spaced_width(d, handle, f_small, 1.5)
    spaced_text(d, (w / 2 - hw / 2, cy + 250), handle, f_small, MUTED, spacing=1.5, anchor="la")

    return img.convert("RGB")


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate the Dinesh news-clips channel avatar + banner")
    ap.add_argument("--out", default="output/branding_dinesh")
    ap.add_argument("--title", default="DINESH")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    avatar = make_avatar(800)
    avatar.save(out / "avatar.png", optimize=True)
    banner = make_banner(2048, 1152, args.title)
    banner.save(out / "banner.png", optimize=True)
    print(f"Wrote {out / 'avatar.png'} (800x800) and {out / 'banner.png'} (2048x1152)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
