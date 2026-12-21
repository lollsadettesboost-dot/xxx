"""Server stats dashboard images (Pillow) - 4 tabs: messages, overview, activity, membership."""
import io
from PIL import Image, ImageDraw
from utils.rankcard import _font

W, H = 1200, 680
BG, CARD, CARD_LN = (13, 13, 15), (17, 17, 20), (36, 36, 41)
ROW, ROW_LN = (10, 10, 12), (30, 30, 35)
TXT, SUB = (240, 240, 245), (135, 135, 148)
BLUE, GREEN, PINK, GOLD = (59, 130, 246), (134, 200, 170), (200, 130, 160), (230, 190, 90)


def fmt(n):
    return f"{int(n):,}"


def fmt3(x):
    return f"{x:,.3f}"


def dur(secs):
    secs = int(secs)
    h, m = divmod(secs // 60, 60)
    return f"{h}h {m}m" if h else f"{m}m"


def _rr(d, box, r=18, fill=CARD, line=CARD_LN):
    d.rounded_rectangle(box, r, fill=fill, outline=line, width=2)


def _text(d, xy, s, size=20, fill=TXT, bold=False, anchor="la"):
    d.text(xy, str(s), font=_font(size, bold), fill=fill, anchor=anchor)


def _icon(img, src, xy, size):
    if src is None:
        return
    im = src.resize((size, size)).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size, size), size // 4, fill=255)
    img.paste(im, xy, mask)


def _stat_row(d, x, y, w, label, value, unit, h=46):
    _rr(d, (x, y, x + w, y + h), 10, ROW, ROW_LN)
    _text(d, (x + 14, y + h // 2), label, 14, TXT, True, "lm")
    _text(d, (x + 74, y + h // 2), value, 21, TXT, False, "lm")
    if unit:
        vw = d.textlength(str(value), font=_font(21))
        _text(d, (x + 74 + vw + 12, y + h // 2 + 2), unit, 13, SUB, False, "lm")


def _list_row(d, x, y, w, name, n, h=46):
    _rr(d, (x, y, x + w, y + h), 10, ROW, ROW_LN)
    _text(d, (x + 16, y + h // 2), name[:22], 16, TXT, True, "lm")
    _text(d, (x + w - 120, y + h // 2), fmt(n), 19, TXT, False, "rm")
    _text(d, (x + w - 100, y + h // 2 + 2), "messages", 13, SUB, False, "lm")


def _header(img, d, title, bot_name, bot_av, mark="#"):
    _text(d, (36, 34), mark, 34, TXT, True)
    _text(d, (80, 36), title, 30, TXT, True)
    _icon(img, bot_av, (82, 78), 22)
    _text(d, (110, 89), bot_name, 14, SUB, False, "lm")


def _footer(img, d, bot_name, bot_av):
    t = f"Powered by {bot_name.lower()}"
    tw = d.textlength(t, font=_font(14))
    _icon(img, bot_av, (int(W - 40 - tw - 32), H - 52), 24)
    _text(d, (W - 40, H - 40), t, 14, SUB, False, "rm")


def _axis_nice(m):
    m = max(m, 1)
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 50000, 100000):
        if m <= step * 4:
            return step * 4 if step * 4 >= m else m
    return m


def _chart(d, box, labels, series, fill_first=False, ylabels=True):
    x0, y0, x1, y1 = box
    _rr(d, box, 14, (14, 14, 17), ROW_LN)
    px0, py0, px1, py1 = x0 + 54, y0 + 18, x1 - 20, y1 - 42
    top = _axis_nice(max([max(v) if v else 0 for _, v in series] + [1]))
    for i in range(5):
        y = py1 - (py1 - py0) * i / 4
        d.line((px0, y, px1, y), fill=(26, 26, 30), width=1)
        if ylabels:
            _text(d, (px0 - 10, y), int(top * i / 4), 12, SUB, False, "rm")
    n = len(labels)
    for i in range(0, n):
        x = px0 + (px1 - px0) * (i / max(n - 1, 1))
        d.line((x, py0, x, py1), fill=(22, 22, 26), width=1)
    ticks = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1}) if n > 1 else [0]
    for i in ticks:
        x = px0 + (px1 - px0) * (i / max(n - 1, 1))
        _text(d, (x, py1 + 18), labels[i], 12, SUB, False, "mm")
    for k, (color, vals) in enumerate(series):
        pts = [(px0 + (px1 - px0) * (i / max(n - 1, 1)), py1 - (py1 - py0) * (v / top)) for i, v in enumerate(vals)]
        if len(pts) == 1:
            pts = [(px0, pts[0][1]), (px1, pts[0][1])]
        if fill_first and k == 0:
            ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(ov).polygon(pts + [(pts[-1][0], py1), (pts[0][0], py1)], fill=color + (45,))
            d._image.paste(ov, (0, 0), ov)
        d.line(pts, fill=color, width=3, joint="curve")


def render(tab, v):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d._image = img
    P, ba, bn = v["period"], v["bot_av"], v["bot_name"]
    days = max(v["days"], 1)

    if tab == "messages":
        _header(img, d, "Messages", v['guild_name'], v['guild_icon'])
        # row 1: three cards
        cw, gap, x, y, h = 360, 20, 36, 112, 232
        _rr(d, (x, y, x + cw, y + h))
        _text(d, (x + 20, y + 26), "Server Lookback", 18, TXT, True, "lm")
        _rr(d, (x + 16, y + 52, x + cw - 16, y + h - 16), 12, ROW, ROW_LN)
        _text(d, (x + cw // 2, y + 128), fmt(v["msgs"]), 50, TXT, True, "mm")
        _text(d, (x + cw // 2, y + 168), "messages", 14, SUB, False, "mm")
        x2 = x + cw + gap
        _rr(d, (x2, y, x2 + cw, y + h))
        _text(d, (x2 + 20, y + 26), "Messages", 18, TXT, True, "lm")
        x3 = x2 + cw + gap
        _rr(d, (x3, y, x3 + cw - 4, y + h))
        _text(d, (x3 + 20, y + 26), "Daily Average", 18, TXT, True, "lm")
        for index, span in enumerate((1, 7, 30)):
            count = v['period_counts'][span]
            average = f'{count / span:.1f}'.rstrip('0').rstrip('.')
            _stat_row(d, x2 + 16, y + 52 + index * 56, cw - 32, f'{span}D', fmt(count), 'messages')
            _stat_row(d, x3 + 16, y + 52 + index * 56, cw - 36, f'{span}D', average, '/ day')
        # row 2: two lists
        y2, h2, w2 = 364, 250, 556
        for k, (title, rows) in enumerate((("Top Message Members", v["top_members"]), ("Top Message Channels", v["top_channels"]))):
            bx = 36 + k * (w2 + 16)
            _rr(d, (bx, y2, bx + w2, y2 + h2))
            _text(d, (bx + 20, y2 + 26), title, 18, TXT, True, "lm")
            for i, (name, n) in enumerate(rows[:3]):
                _list_row(d, bx + 16, y2 + 52 + i * 60, w2 - 32, name, n)
            if not rows:
                _text(d, (bx + w2 // 2, y2 + 140), "No data yet", 16, SUB, False, "mm")
    elif tab == "overview":
        _icon(img, v["guild_icon"], (36, 28), 64)
        _text(d, (118, 52), v["guild_name"][:34], 28, TXT, True, "lm")
        _text(d, (118, 88), f"{fmt(v['members'])} members", 15, SUB, False, "lm")
        for k, (lab, val) in enumerate((("CREATED", v["created"]), ("MEMBERS", fmt(v["members"])))):
            bx = W - 36 - (k + 1) * 190 - k * 14 if k == 0 else W - 36 - 120
            bx = W - 36 - 190 - 14 - 120 if k == 0 else W - 36 - 120
            bw = 190 if k == 0 else 120
            _rr(d, (bx, 28, bx + bw, 92), 14, CARD, CARD_LN)
            _text(d, (bx + 16, 46), lab, 11, SUB, False, "lm")
            _text(d, (bx + 16, 70), val, 16, TXT, True, "lm")
        cw, gap, y, h = 360, 20, 112, 236
        cards = [("Messages", [(P, fmt(v["msgs"]), "messages"), ("AVG", fmt3(v["msgs"] / days), "messages")]),
                 ("Member Changes", [(P, fmt(v["joins"] + v["leaves"]), "members"), ("AVG", fmt3((v["joins"] + v["leaves"]) / days), "members")]),
                 ("Voice Activity", [(P, dur(v["voice"]), ""), ("AVG", fmt3(v["voice"] / 60 / days), "per day")])]
        for k, (title, rows) in enumerate(cards):
            bx = 36 + k * (cw + gap)
            _rr(d, (bx, y, bx + cw - (4 if k == 2 else 0), y + h))
            _text(d, (bx + 20, y + 26), title, 18, TXT, True, "lm")
            for i, (a, b, c) in enumerate(rows):
                _stat_row(d, bx + 16, y + 52 + i * 56, cw - 32, a, b, c)
        y2, h2 = 368, 250
        _rr(d, (36, y2, 36 + 480, y2 + h2))
        _text(d, (56, y2 + 26), "Membership", 18, TXT, True, "lm")
        _stat_row(d, 52, y2 + 52, 448, "JOINED", fmt(v["joins"]), "members")
        _stat_row(d, 52, y2 + 108, 448, "LEFT", fmt(v["leaves"]), "members")
        _rr(d, (532, y2, W - 36, y2 + h2))
        _text(d, (552, y2 + 26), "Activity trend", 18, TXT, True, "lm")
        _chart(d, (548, y2 + 46, W - 52, y2 + h2 - 14), v["labels"], [(BLUE, v["s_msgs"])], fill_first=True)
    elif tab == "activity":
        _header(img, d, "Activity", v['guild_name'], v['guild_icon'], "~")
        lx = W - 36
        for lab, col in (("Voice", GOLD), ("Member Changes", PINK), ("Messages", BLUE)):
            tw = d.textlength(lab, font=_font(14))
            _text(d, (lx, 52), lab, 14, TXT, False, "rm")
            d.rounded_rectangle((lx - tw - 22, 46, lx - tw - 10, 58), 3, fill=col)
            lx -= tw + 46
        _chart(d, (36, 112, W - 36, H - 78), v["labels"], [(BLUE, v["s_msgs"]), (PINK, v["s_mem"]), (GOLD, v["s_voice"])])
    else:
        _header(img, d, "Membership", v['guild_name'], v['guild_icon'], "~")
        lx = W - 36
        for lab, col, tot in (("Leaves", PINK, v["leaves"]), ("Joins", GREEN, v["joins"])):
            t = f"{tot}"
            _text(d, (lx, 52), t, 13, SUB, False, "rm")
            lx -= d.textlength(t, font=_font(13)) + 8
            _text(d, (lx, 52), lab, 14, TXT, False, "rm")
            lx -= d.textlength(lab, font=_font(14)) + 22
            d.rounded_rectangle((lx, 46, lx + 12, 58), 3, fill=col)
            lx -= 34
        _chart(d, (36, 112, W - 36, H - 78), v["labels"], [(GREEN, v["s_joins"]), (PINK, v["s_leaves"])])
    _text(d, (36, H - 40), f'Server Lookback: Last {days} days  —  Timezone: UTC', 12, SUB, False, 'lm')
    _footer(img, d, bn, ba)
    out = io.BytesIO()
    img.save(out, "PNG")
    out.seek(0)
    return out
