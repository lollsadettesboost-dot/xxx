"""Rank / level-up card images (Pillow). Fonts system mein na ho to Pillow ka default font use hota hai."""
import io
import aiohttp
from PIL import Image, ImageDraw, ImageFont

STYLES = {
    "Default": {"bg": (43, 45, 49), "panel": (30, 31, 34), "bar": (88, 101, 242), "text": (255, 255, 255), "sub": (181, 186, 193)},
    "Midnight": {"bg": (15, 17, 26), "panel": (24, 27, 40), "bar": (126, 87, 194), "text": (236, 236, 255), "sub": (150, 150, 190)},
    "Sakura": {"bg": (255, 228, 236), "panel": (255, 245, 248), "bar": (236, 72, 153), "text": (60, 20, 40), "sub": (150, 90, 120)},
    "Neon": {"bg": (10, 10, 10), "panel": (22, 22, 22), "bar": (0, 255, 170), "text": (255, 255, 255), "sub": (0, 200, 140)},
    "Ocean": {"bg": (8, 47, 73), "panel": (12, 74, 110), "bar": (56, 189, 248), "text": (240, 249, 255), "sub": (186, 230, 253)},
}


def _font(size, bold=False):
    for name in (("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


async def _avatar(url):
    try:
        async with aiohttp.ClientSession() as s, s.get(url) as r:
            return Image.open(io.BytesIO(await r.read())).convert("RGBA")
    except Exception:
        return Image.new("RGBA", (256, 256), (88, 101, 242, 255))


def _circle(img, size):
    img = img.resize((size, size))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size, size), fill=255)
    out = Image.new("RGBA", (size, size))
    out.paste(img, (0, 0), mask)
    return out


async def render(name, avatar_url, level, xp, needed, rank=None, style="Default", title=None, server=None) -> io.BytesIO:
    """Original jaisa card: upar 'LEVELING SYSTEM — server', beech mein avatar + naam, right mein bada LEVEL number."""
    st = STYLES.get(style, STYLES["Default"])
    W, H = 934, 282
    img = Image.new("RGBA", (W, H), st["bg"])
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((12, 12, W - 12, H - 12), 24, fill=st["panel"])
    d.text((40, 30), f"LEVELING SYSTEM — {server or 'Server'}"[:48].upper(), font=_font(15, True), fill=st["sub"])
    av = _circle(await _avatar(avatar_url), 150)
    img.paste(av, (40, 70), av)
    d.text((220, 84), (title or name)[:20], font=_font(40, True), fill=st["text"])
    if rank:
        d.text((220, 136), f"RANK #{rank}", font=_font(22, True), fill=st["sub"])
    d.text((W - 50, 40), "LEVEL", font=_font(20, True), fill=st["sub"], anchor="ra")
    d.text((W - 50, 62), str(level), font=_font(96, True), fill=st["bar"], anchor="ra")
    d.text((W - 50, 190), f"{xp:,} / {needed:,} XP", font=_font(22), fill=st["sub"], anchor="ra")
    x0, y0, x1, y1 = 40, 222, W - 50, 246
    d.rounded_rectangle((x0, y0, x1, y1), 12, fill=st["bg"])
    fill = x0 + int((x1 - x0) * max(0.0, min(1.0, xp / max(needed, 1))))
    if fill > x0 + 24:
        d.rounded_rectangle((x0, y0, fill, y1), 12, fill=st["bar"])
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf
