"""
Level-up card renderer (Pillow).

Background  : the member's profile banner, or their avatar (blurred) when they have no banner.
Avatar      : circular avatar with the member's equipped avatar decoration drawn on top.
Output      : PNG bytes, rendered at 2x for crisp text.
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

BASE_W, BASE_H = 720, 208
S = 2                                   # supersample factor
W, H = BASE_W * S, BASE_H * S

PINK = (255, 128, 200)
TITLE = (238, 168, 226)
XP_GREEN = (112, 226, 168)
WHITE = (255, 255, 255)
MUTED = (200, 200, 214)

_FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"


def _font(size: float, weight: str = "Medium") -> ImageFont.FreeTypeFont:
    px = max(1, round(size * S))
    for path in (_FONTS / f"Poppins-{weight}.ttf", _FONTS / "Poppins-Medium.ttf"):
        try:
            return ImageFont.truetype(str(path), px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


def _cover(img: Image.Image) -> Image.Image:
    scale = max(W / img.width, H / img.height)
    img = img.resize((max(W, round(img.width * scale)), max(H, round(img.height * scale))), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def _open(data: Optional[bytes]) -> Optional[Image.Image]:
    if not data:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        img.seek(0)                      # first frame of animated banners / decorations
        return img.convert("RGBA")
    except Exception:
        return None


def _circle(im: Image.Image, size: int) -> Image.Image:
    big = size * 4
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, big - 1, big - 1), fill=255)
    out = im.convert("RGBA").resize((size, size), Image.LANCZOS)
    out.putalpha(mask.resize((size, size), Image.LANCZOS))
    return out


def _fit_text(d: ImageDraw.ImageDraw, text: str, weight: str, start: float, min_size: float, max_w: int):
    size = start
    while size > min_size:
        f = _font(size, weight)
        if d.textlength(text, font=f) <= max_w:
            return text, f
        size -= 1
    f = _font(min_size, weight)
    while text and d.textlength(text + "...", font=f) > max_w:
        text = text[:-1]
    return text + "...", f


def render(*, name: str, handle: str, guild_name: str, level: int, into: int, need: int, total: int,
           avatar: Optional[bytes], banner: Optional[bytes] = None, decoration: Optional[bytes] = None,
           label: str = "LEVEL REACHED") -> bytes:
    av_img = _open(avatar)
    bn_img = _open(banner)

    # ---- background: banner, else blurred avatar, else flat colour
    if bn_img is not None:
        bg = _cover(bn_img.convert("RGB"))
    elif av_img is not None:
        bg = _cover(av_img.convert("RGB")).filter(ImageFilter.GaussianBlur(10 * S))
    else:
        bg = Image.new("RGB", (W, H), (30, 30, 46))
    img = bg.convert("RGBA")

    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    sd.rectangle((0, 0, W, H), fill=(8, 12, 20, 120))                      # overall darkening
    split = 518 * S
    sd.rectangle((split, 0, W, H), fill=(6, 8, 16, 120))                   # level panel
    sd.line((204 * S, 134 * S, 500 * S, 134 * S), fill=(255, 255, 255, 90), width=S)   # divider
    img = Image.alpha_composite(img, shade)
    d = ImageDraw.Draw(img)

    # ---- avatar + equipped decoration
    av_size = 116 * S
    cx, cy = 105 * S, BASE_H * S // 2
    if av_img is not None:
        img.alpha_composite(_circle(av_img, av_size), (cx - av_size // 2, cy - av_size // 2))
    else:
        d.ellipse((cx - av_size // 2, cy - av_size // 2, cx + av_size // 2, cy + av_size // 2), fill=(70, 70, 90))
    deco_img = _open(decoration)
    if deco_img is not None:
        deco_size = round(av_size * 1.2)          # Discord draws decorations at 1.2x the avatar
        deco_img = deco_img.resize((deco_size, deco_size), Image.LANCZOS)
        img.alpha_composite(deco_img, (cx - deco_size // 2, cy - deco_size // 2))

    # ---- left column text
    x0, max_w = 204 * S, (500 - 204) * S
    d.text((x0, 34 * S), f"LEVELING SYSTEM • {guild_name}"[:48], font=_font(12.5, "Medium"), fill=TITLE)
    text, f = _fit_text(d, name, "Medium", 32, 20, max_w)
    d.text((x0, 52 * S), text, font=f, fill=WHITE)
    text, f = _fit_text(d, f"@{handle}", "Light", 15, 11, max_w)
    d.text((x0, 100 * S), text, font=f, fill=MUTED)
    d.text((x0, 150 * S), f"XP {into:,} / {need:,}", font=_font(12, "Medium"), fill=XP_GREEN)

    # ---- right panel
    px = (518 + 720) // 2 * S
    d.text((px, 34 * S), "LEVEL", font=_font(12.5, "Medium"), fill=TITLE, anchor="mm")
    d.text((px, 86 * S), str(level), font=_font(66 if level < 100 else 54, "Medium"), fill=PINK, anchor="mm")
    d.text((px, 150 * S), label, font=_font(12, "Bold"), fill=WHITE, anchor="mm")
    d.text((px, 174 * S), f"TOTAL XP {total:,}", font=_font(10, "Medium"), fill=MUTED, anchor="mm")

    # ---- rounded corners
    mask = Image.new("L", (W * 2, H * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W * 2 - 1, H * 2 - 1), radius=28 * S * 2, fill=255)
    img.putalpha(mask.resize((W, H), Image.LANCZOS))

    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()
