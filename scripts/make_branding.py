#!/usr/bin/env python3
"""Generate the Pdoggspeaks Shorts avatar (800x800) and banner (2048x1152).

Pure PIL graphics in the same palette as the rendered Shorts (navy, amber,
cyan, red cricket ball).  Everything important sits inside YouTube's circular
avatar crop and the 1235x338 banner safe area.

Usage:
  python scripts/make_branding.py [--out output/branding]
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

NAVY = (13, 19, 33)
NAVY_LIGHT = (24, 36, 62)
AMBER = (255, 193, 7)
CYAN = (0, 229, 255)
RED = (255, 77, 109)
BALL = (200, 30, 45)
WHITE = (245, 247, 250)
MUTED = (154, 167, 189)

FONT_BLACK = r"C:\Windows\Fonts\ariblk.ttf"
FONT_BOLD = r"C:\Windows\Fonts\arialbd.ttf"
FONT_REG = r"C:\Windows\Fonts\arial.ttf"
FONT_FALLBACK = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    for candidate in (path, FONT_FALLBACK):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def spaced_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, fnt, fill, spacing: float = 0.0, anchor: str = "la") -> float:
    """Draw tracked text; anchor 'la'/'ma' = top-left/top-centre, 'lm'/'mm' = middle."""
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


def draw_ball(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float) -> None:
    """A red cricket ball with a white seam."""
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=BALL, outline=(120, 12, 24), width=max(2, int(r * 0.06)))
    # highlight
    draw.ellipse((cx - r * 0.62, cy - r * 0.68, cx - r * 0.12, cy - r * 0.28), fill=(255, 120, 120))
    # seam: two arcs
    w = max(2, int(r * 0.07))
    for off in (-r * 0.18, r * 0.18):
        pts = []
        for i in range(41):
            t = -1 + 2 * i / 40
            x = cx + off + r * 0.22 * math.sin(t * math.pi) * (1 if off > 0 else -1) * 0.7
            y = cy + t * r * 0.93
            pts.append((x, y))
        draw.line(pts, fill=WHITE, width=w, joint="curve")
    for i in range(9):
        t = -0.8 + 1.6 * i / 8
        for off in (-r * 0.18, r * 0.18):
            x = cx + off + r * 0.22 * math.sin(t * math.pi) * (1 if off > 0 else -1) * 0.7
            y = cy + t * r * 0.93
            draw.line((x - r * 0.09, y + r * 0.05, x + r * 0.09, y - r * 0.05), fill=WHITE, width=max(1, int(r * 0.035)))


def draw_stumps(draw: ImageDraw.ImageDraw, cx: float, base_y: float, h: float, gap: float, width: float, colour) -> None:
    top = base_y - h
    rad = width / 2
    for i in (-1, 0, 1):
        x = cx + i * gap
        draw.rounded_rectangle((x - rad, top, x + rad, base_y), radius=rad, fill=colour)
    # bails
    for i in (-1, 0):
        x0 = cx + i * gap + rad + gap * 0.12
        draw.rounded_rectangle((x0, top - width * 0.55, cx + (i + 1) * gap - rad - gap * 0.12, top - width * 0.1), radius=rad * 0.5, fill=WHITE)


# --------------------------------------------------------------------------- avatar
def make_avatar(size: int = 800) -> Image.Image:
    s = 2  # supersample
    W = size * s
    img = Image.new("RGB", (W, W), NAVY)
    # diagonal glow bands
    grad = Image.new("RGB", (W, W), NAVY)
    gd = ImageDraw.Draw(grad)
    for y in range(W):
        t = y / W
        c = tuple(int(NAVY[i] + (NAVY_LIGHT[i] - NAVY[i]) * (0.35 + 0.65 * t)) for i in range(3))
        gd.line((0, y, W, y), fill=c)
    img = grad
    overlay = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    # amber diagonal slash
    od.polygon([(int(W * 0.62), 0), (W, 0), (W, int(W * 0.42)), (int(W * 0.30), W), (0, W), (0, int(W * 0.60))], fill=(255, 193, 7, 26))
    od.polygon([(int(W * 0.80), 0), (int(W * 0.90), 0), (int(W * 0.36), W), (int(W * 0.26), W)], fill=(0, 229, 255, 20))
    img = Image.alpha_composite(img.convert("RGBA"), overlay)
    d = ImageDraw.Draw(img)

    # emblem block centered, inside circular safe zone
    f_big = font(FONT_BLACK, int(W * 0.40))
    # soft shadow
    shadow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.text((W * 0.5, W * 0.455), "PS", font=f_big, fill=(0, 0, 0, 150), anchor="mm")
    shadow = shadow.filter(ImageFilter.GaussianBlur(int(W * 0.014)))
    img = Image.alpha_composite(img, shadow)
    d = ImageDraw.Draw(img)

    # P white, S amber
    # measure to split cleanly
    wP = d.textlength("P", font=f_big)
    wS = d.textlength("S", font=f_big)
    total = wP + wS - W * 0.035
    x = W * 0.5 - total / 2
    y_mid = W * 0.45
    d.text((x, y_mid), "P", font=f_big, fill=WHITE, anchor="lm")
    d.text((x + wP - W * 0.035, y_mid), "S", font=f_big, fill=AMBER, anchor="lm")

    # underline: stumps + ball
    base_y = W * 0.685
    draw_stumps(d, W * 0.435, base_y, W * 0.105, W * 0.050, W * 0.022, CYAN)
    draw_ball(d, W * 0.585, base_y - W * 0.052, W * 0.060)

    # subtle ring for depth
    d.ellipse((W * 0.02, W * 0.02, W * 0.98, W * 0.98), outline=(255, 255, 255, 18), width=int(W * 0.012))

    return img.convert("RGB").resize((size, size), Image.LANCZOS)


# --------------------------------------------------------------------------- banner
def make_banner(w: int = 2048, h: int = 1152) -> Image.Image:
    s = 2
    W, H = w * s, h * s
    # vertical navy gradient
    img = Image.new("RGB", (W, H), NAVY)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        c = tuple(int(NAVY[i] + (NAVY_LIGHT[i] - NAVY[i]) * (0.25 + 0.5 * t)) for i in range(3))
        d.line((0, y, W, y), fill=c)
    # radial glow centre
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((W * 0.14, H * 0.10, W * 0.86, H * 0.95), fill=(60, 95, 165, 70))
    glow = glow.filter(ImageFilter.GaussianBlur(int(W * 0.06)))
    img = Image.alpha_composite(img.convert("RGBA"), glow)
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # diagonal speed lines (broadcast look)
    for i, (x0, width, alpha) in enumerate([
        (W * 0.02, W * 0.035, 60), (W * 0.09, W * 0.012, 34), (W * 0.70, W * 0.045, 40),
        (W * 0.80, W * 0.015, 30), (W * 0.90, W * 0.030, 50),
    ]):
        col = (255, 193, 7, alpha) if i % 2 == 0 else (0, 229, 255, alpha)
        od.polygon([(x0 + H * 0.45, 0), (x0 + width + H * 0.45, 0), (x0 + width, H), (x0, H)], fill=col)
    # amber bottom-left corner wedge and cyan top-right wedge
    od.polygon([(0, H), (0, H * 0.74), (W * 0.22, H)], fill=(255, 193, 7, 36))
    od.polygon([(W, 0), (W, H * 0.24), (W * 0.80, 0)], fill=(0, 229, 255, 30))
    img = Image.alpha_composite(img, overlay)
    d = ImageDraw.Draw(img)

    # decorative cricket graphics OUTSIDE safe area: big faded ball top-left, stumps bottom-right
    deco = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(deco)
    dd.ellipse((W * 0.045, H * 0.13, W * 0.045 + H * 0.26, H * 0.13 + H * 0.26), outline=(255, 193, 7, 70), width=int(W * 0.006))
    dd.ellipse((W * 0.085, H * 0.20, W * 0.085 + H * 0.18, H * 0.20 + H * 0.18), outline=(0, 229, 255, 45), width=int(W * 0.004))
    for k in range(3):
        x = W * 0.84 + k * W * 0.022
        dd.rounded_rectangle((x, H * 0.72, x + W * 0.010, H * 0.90), radius=W * 0.005, fill=(0, 229, 255, 55))
    # dotted grid lines
    for k in range(24):
        y = H * 0.02 + k * H * 0.042
        dd.line((0, y, W * 0.30, y), fill=(255, 255, 255, 12), width=2)
    img = Image.alpha_composite(img, deco)
    d = ImageDraw.Draw(img)

    # ---- text/art is stacked on its own layer, then fitted into YouTube's 1235x338 ----
    # ---- centre safe area (the part TVs and small embeds actually show). ----
    def tracked(text: str, fnt, fill, spacing: float = 0.0, shadow=None) -> Image.Image:
        """Render tracked text on a tightly cropped transparent canvas."""
        total = spaced_width(ImageDraw.Draw(Image.new("RGBA", (4, 4))), text, fnt, spacing)
        asc, desc = fnt.getmetrics()
        pad = int(fnt.size * 0.30) + (max(shadow[0]) if shadow else 0)
        layer = Image.new("RGBA", (int(total) + pad * 2, asc + desc + pad * 2), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        if shadow:
            off, col = shadow
            spaced_text(ld, (pad + off[0], pad + off[1]), text, fnt, col, spacing=spacing)
        spaced_text(ld, (pad, pad), text, fnt, fill, spacing=spacing)
        return layer.crop(layer.getbbox())

    f_pill = font(FONT_BOLD, 30 * s)
    f_title = font(FONT_BLACK, 90 * s)
    f_shorts = font(FONT_BLACK, 118 * s)
    f_tag = font(FONT_BOLD, 25 * s)

    # pill badge
    pill_txt = tracked("CRICKET DECODED IN UNDER A MINUTE", f_pill, (8, 24, 36, 255), spacing=3 * s)
    pad_x, pad_y = 24 * s, 9 * s
    pill = Image.new("RGBA", (pill_txt.width + 2 * pad_x, pill_txt.height + 2 * pad_y), (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle((0, 0, pill.width - 1, pill.height - 1), radius=pill.height / 2, fill=(0, 229, 255, 255))
    pill.alpha_composite(pill_txt, (pad_x, pad_y))

    # PDOGGSPEAKS
    title = tracked("PDOGGSPEAKS", f_title, WHITE + (255,), spacing=8 * s, shadow=((4 * s, 4 * s), (0, 0, 0, 140)))

    # SHORTS row: red ball + word + cyan stumps
    sh_txt = tracked("SHORTS", f_shorts, AMBER + (255,), spacing=18 * s, shadow=((4 * s, 4 * s), (0, 0, 0, 140)))
    row_h = sh_txt.height
    ball_d = int(row_h * 0.56)
    ball = Image.new("RGBA", (ball_d + 4, ball_d + 4), (0, 0, 0, 0))
    draw_ball(ImageDraw.Draw(ball), (ball_d + 4) / 2, (ball_d + 4) / 2, ball_d / 2)
    stump_w, stump_gap, stumps_h = 7 * s, 15 * s, int(row_h * 0.80)
    stumps_w = 4 * stump_gap + stump_w
    stumps = Image.new("RGBA", (stumps_w + 4, row_h + 4), (0, 0, 0, 0))
    draw_stumps(ImageDraw.Draw(stumps), (stumps_w + 4) / 2, row_h - 1, stumps_h, stump_gap, stump_w, CYAN + (255,))
    gap = 20 * s
    row = Image.new("RGBA", (ball.width + gap + sh_txt.width + gap + stumps.width, row_h), (0, 0, 0, 0))
    row.alpha_composite(ball, (0, (row_h - ball.height) // 2 + 2 * s))
    row.alpha_composite(sh_txt, (ball.width + gap, 0))
    row.alpha_composite(stumps, (ball.width + gap + sh_txt.width + gap, 0))

    # tagline
    tag = tracked("Full cricket analysis on @Pdoggspeaks  •  New Shorts daily", f_tag, MUTED + (255,), spacing=0.5 * s)

    # vertical stack
    g1, g2, g3 = 12 * s, 8 * s, 13 * s
    bw = max(pill.width, title.width, row.width, tag.width)
    bh = pill.height + g1 + title.height + g2 + row.height + g3 + tag.height
    blk = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    y = 0
    for part, gap_after in ((pill, g1), (title, g2), (row, g3), (tag, 0)):
        blk.alpha_composite(part, ((bw - part.width) // 2, y))
        y += part.height + gap_after

    # fit into the 1235x338 safe area (all values here are supersampled) and centre it
    safe_w, safe_h = 1235 * s, 338 * s
    scale = min(1.0, safe_w / bw, safe_h / bh)
    if scale < 1.0:
        blk = blk.resize((int(bw * scale), int(bh * scale)), Image.LANCZOS)
        bw, bh = blk.size
    px = int((W - bw) / 2)
    py = int((H - bh) / 2)
    # soft dark underlay keeps the block readable over the decorations
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shade).rounded_rectangle(
        (px - 34 * s, py - 6 * s, px + bw + 34 * s, py + bh + 14 * s), radius=44 * s, fill=(5, 9, 18, 115))
    shade = shade.filter(ImageFilter.GaussianBlur(18 * s))
    img = Image.alpha_composite(img, shade)
    img.alpha_composite(blk, (px, py))

    return img.convert("RGB").resize((w, h), Image.LANCZOS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="output/branding")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    avatar = make_avatar(800)
    avatar.save(out / "avatar.png", optimize=True)
    banner = make_banner(2048, 1152)
    banner.save(out / "banner.png", optimize=True)
    print(f"Wrote {out / 'avatar.png'} ({avatar.size[0]}x{avatar.size[1]})")
    print(f"Wrote {out / 'banner.png'} ({banner.size[0]}x{banner.size[1]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
