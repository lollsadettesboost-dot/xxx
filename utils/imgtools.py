"""Image effects aur meme templates (sab Pillow se, koi API key nahi)."""
import io
import random
import textwrap
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageChops
from utils.rankcard import _font


def to_bytes(img, fmt="PNG"):
    b = io.BytesIO()
    img.save(b, fmt)
    b.seek(0)
    return b


def load(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.seek(0)
    return img.convert("RGBA")


def fit(img, max_side=768):
    img = img.copy()
    img.thumbnail((max_side, max_side))
    return img


def wrap(draw, text, font, width):
    lines, cur = [], ""
    for word in text.split():
        test = f"{cur} {word}".strip()
        if draw.textlength(test, font=font) <= width:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


# ---------------- effects
def blur(img):
    return img.filter(ImageFilter.GaussianBlur(6))


def canny(img):
    e = ImageOps.grayscale(img.convert("RGB")).filter(ImageFilter.FIND_EDGES)
    return ImageOps.autocontrast(e).convert("RGBA")


def invert(img):
    r, g, b, a = img.split()
    return Image.merge("RGBA", (*ImageOps.invert(Image.merge("RGB", (r, g, b))).split(), a))


def glitch(img):
    r, g, b, a = img.split()
    r = ImageChops.offset(r, random.randint(6, 14), 0)
    b = ImageChops.offset(b, -random.randint(6, 14), 0)
    out = Image.merge("RGBA", (r, g, b, a))
    px = out.load()
    w, h = out.size
    for _ in range(8):  # beech beech mein slices khiskao
        y = random.randint(0, h - 10)
        hh = random.randint(3, 12)
        shift = random.randint(-25, 25)
        band = out.crop((0, y, w, y + hh))
        out.paste(ImageChops.offset(band, shift, 0), (0, y))
    return out


def reflection(img):
    w, h = img.size
    flip = ImageOps.flip(img)
    mask = Image.linear_gradient("L").resize((w, h)).point(lambda p: 255 - p)
    mask = ImageChops.multiply(mask, Image.new("L", (w, h), 140))
    out = Image.new("RGBA", (w, h * 2), (0, 0, 0, 0))
    out.paste(img, (0, 0))
    out.paste(flip, (0, h), mask)
    return out


def caption(img, text):
    img = fit(img)
    w, h = img.size
    f = _font(max(22, w // 14), True)
    d = ImageDraw.Draw(img)
    lines = wrap(d, text, f, w - 30)
    lh = f.size + 8
    top = lh * len(lines) + 30
    out = Image.new("RGBA", (w, h + top), "white")
    out.paste(img, (0, top), img)
    d = ImageDraw.Draw(out)
    for n, l in enumerate(lines):
        d.text((w / 2, 15 + n * lh), l, font=f, fill="black", anchor="ma")
    return out


# ---------------- memes (drawn)
def wanted(avatar):
    W, H = 600, 820
    out = Image.new("RGBA", (W, H), (222, 196, 150))
    d = ImageDraw.Draw(out)
    d.rectangle((15, 15, W - 15, H - 15), outline=(90, 60, 30), width=8)
    d.text((W / 2, 40), "WANTED", font=_font(110, True), fill=(70, 40, 20), anchor="ma")
    av = ImageOps.grayscale(avatar.convert("RGB").resize((440, 440))).convert("RGBA")
    av = Image.blend(av, Image.new("RGBA", av.size, (180, 140, 90)), 0.25)
    out.paste(av, (80, 175))
    d.rectangle((80, 175, 520, 615), outline=(70, 40, 20), width=6)
    d.text((W / 2, 640), "DEAD OR ALIVE", font=_font(52, True), fill=(70, 40, 20), anchor="ma")
    d.text((W / 2, 715), f"$ {random.randint(1, 99) * 1000:,} REWARD", font=_font(46, True), fill=(120, 30, 20), anchor="ma")
    return out


def rip(avatar, name):
    W, H = 600, 700
    out = Image.new("RGBA", (W, H), (120, 170, 110))
    d = ImageDraw.Draw(out)
    d.rounded_rectangle((90, 80, 510, 700), 200, fill=(150, 150, 155), outline=(90, 90, 95), width=8)
    d.text((W / 2, 150), "R.I.P", font=_font(90, True), fill=(60, 60, 65), anchor="ma")
    av = ImageOps.grayscale(avatar.convert("RGB").resize((220, 220))).convert("RGBA")
    out.paste(av, (190, 270))
    d.text((W / 2, 510), name[:18], font=_font(42, True), fill=(50, 50, 55), anchor="ma")
    d.text((W / 2, 570), "gone but not forgotten", font=_font(26), fill=(60, 60, 65), anchor="ma")
    return out


def alert(text):
    W = 640
    f = _font(30)
    tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    lines = wrap(tmp, text, f, W - 120)
    H = 230 + len(lines) * 40
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    d.rounded_rectangle((20, 20, W - 20, H - 20), 34, fill=(242, 242, 247))
    d.text((W / 2, 55), "Alert", font=_font(36, True), fill="black", anchor="ma")
    for n, l in enumerate(lines):
        d.text((W / 2, 115 + n * 40), l, font=f, fill="black", anchor="ma")
    y = H - 95
    d.line((20, y, W - 20, y), fill=(200, 200, 205), width=2)
    d.text((W / 2, y + 22), "OK", font=_font(36, True), fill=(0, 122, 255), anchor="ma")
    return out


def didyoumean(search, correction):
    W, H = 900, 260
    out = Image.new("RGBA", (W, H), "white")
    d = ImageDraw.Draw(out)
    logo = [("G", (66, 133, 244)), ("o", (234, 67, 53)), ("o", (251, 188, 5)), ("g", (66, 133, 244)), ("l", (52, 168, 83)), ("e", (234, 67, 53))]
    x = 40
    for ch, col in logo:
        d.text((x, 30), ch, font=_font(58, True), fill=col)
        x += d.textlength(ch, font=_font(58, True))
    d.rounded_rectangle((300, 35, 860, 95), 30, outline=(220, 220, 220), width=2)
    d.text((330, 50), search[:40], font=_font(28), fill=(32, 33, 36))
    d.text((40, 160), "Did you mean:", font=_font(32), fill=(234, 67, 53))
    d.text((40 + d.textlength("Did you mean: ", font=_font(32)), 160), correction[:40], font=_font(32, True), fill=(26, 13, 171))
    return out


def facts(text):
    W, H = 700, 520
    out = Image.new("RGBA", (W, H), (250, 245, 230))
    d = ImageDraw.Draw(out)
    d.rectangle((40, 40, W - 40, H - 40), fill=(255, 252, 240), outline=(120, 90, 50), width=6)
    d.text((W / 2, 70), "FACTS", font=_font(64, True), fill=(120, 30, 30), anchor="ma")
    d.line((80, 160, W - 80, 160), fill=(120, 90, 50), width=3)
    f = _font(32)
    for n, l in enumerate(wrap(d, text, f, W - 180)[:7]):
        d.text((W / 2, 190 + n * 42), l, font=f, fill=(40, 30, 20), anchor="ma")
    return out


def quote_card(avatar, text, name):
    W, H = 1000, 420
    out = Image.new("RGBA", (W, H), "black")
    av = ImageOps.grayscale(avatar.convert("RGB").resize((H, H))).convert("RGBA")
    out.paste(av, (0, 0))
    fade = Image.linear_gradient("L").rotate(90).resize((H, H))
    out.paste(Image.new("RGBA", (H, H), "black"), (0, 0), ImageOps.invert(fade))
    d = ImageDraw.Draw(out)
    f = _font(38, True)
    lines = wrap(d, f"“{text}”", f, W - H - 60)[:6]
    y = H / 2 - len(lines) * 24 - 20
    for n, l in enumerate(lines):
        d.text((H + (W - H) / 2, y + n * 48), l, font=f, fill="white", anchor="ma")
    d.text((H + (W - H) / 2, y + len(lines) * 48 + 20), f"— {name}", font=_font(28), fill=(170, 170, 170), anchor="ma")
    return out


def text_meme(lines_top_bottom, bg_color, emoji_text, title):
    """sadcat / poo jaise simple text memes."""
    W, H = 600, 600
    out = Image.new("RGBA", (W, H), bg_color)
    d = ImageDraw.Draw(out)
    d.text((W / 2, H / 2), emoji_text, font=_font(200, True), fill=(255, 255, 255), anchor="mm")
    f = _font(40, True)
    top, bottom = lines_top_bottom
    for n, l in enumerate(wrap(d, top.upper(), f, W - 40)[:3]):
        d.text((W / 2, 30 + n * 46), l, font=f, fill="white", stroke_width=3, stroke_fill="black", anchor="ma")
    if bottom:
        bl = wrap(d, bottom.upper(), f, W - 40)[:3]
        for n, l in enumerate(bl):
            d.text((W / 2, H - 40 - (len(bl) - n) * 46), l, font=f, fill="white", stroke_width=3, stroke_fill="black", anchor="ma")
    d.text((W - 10, H - 10), title, font=_font(16), fill=(255, 255, 255), anchor="rd")
    return out
