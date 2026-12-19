"""Original outline icons banata hai (Pillow se) -> emoji_images/<slot>.png
Chalao:  python tools/make_icons.py    (phir Discord mein  ,emojis sync )
Style badalna ho to neeche W/STROKE/COLOR badlo ya koi icon function edit karo."""
import math
import os
from PIL import Image, ImageDraw

W, STROKE, COL = 512, 30, (236, 236, 242, 255)
OUT = os.path.join(os.path.dirname(__file__), "..", "emoji_images")
ICONS = {}


def icon(name):
    def deco(fn):
        ICONS[name] = fn
        return fn
    return deco


def line(d, pts, w=STROKE):
    d.line(pts, fill=COL, width=w, joint="curve")
    for x, y in (pts[0], pts[-1]):  # gol sire
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=COL)


def rr(d, box, r=60, w=STROKE, fill=None):
    d.rounded_rectangle(box, r, outline=COL, width=w, fill=fill)


def circ(d, c, r, w=STROKE, fill=None):
    d.ellipse((c[0] - r, c[1] - r, c[0] + r, c[1] + r), outline=COL, width=w, fill=fill)


def tri(d, pts):
    d.polygon(pts, fill=COL)


def star(d, c, R, fill=True, w=STROKE):
    pts = []
    for k in range(10):
        a = -math.pi / 2 + k * math.pi / 5
        r = R if k % 2 == 0 else R * 0.45
        pts.append((c[0] + r * math.cos(a), c[1] + r * math.sin(a)))
    d.polygon(pts, fill=COL if fill else None, outline=None if fill else COL)
    if not fill:
        d.line(pts + [pts[0]], fill=COL, width=w, joint="curve")


def arc(d, box, a0, a1, w=STROKE):
    d.arc(box, a0, a1, fill=COL, width=w)


# ---------------- category icons
@icon("module_security")
def _(d):
    line(d, [(256, 60), (100, 110), (100, 250), (256, 455), (412, 250), (412, 110), (256, 60)])


@icon("module_moderation")
def _(d):
    d.polygon([(150, 150), (235, 70), (355, 175), (270, 255)], outline=COL, width=STROKE)
    line(d, [(150, 150), (235, 70), (355, 175), (270, 255), (150, 150)])
    line(d, [(255, 215), (85, 385)])
    line(d, [(250, 440), (450, 440)])
    line(d, [(345, 305), (395, 355)])


@icon("module_logging")
def _(d):
    rr(d, (90, 60, 370, 400), 40)
    for y in (150, 220, 290):
        line(d, [(150, y), (310, y)], 22)
    circ(d, (370, 380), 80, fill=(0, 0, 0, 255))
    line(d, [(370, 330), (370, 380), (405, 395)], 22)


@icon("module_automod")
def _(d):
    rr(d, (70, 110, 442, 400), 90)
    circ(d, (180, 235), 22, fill=COL)
    circ(d, (332, 235), 22, fill=COL)
    arc(d, (170, 250, 342, 370), 20, 160)
    line(d, [(256, 110), (256, 60)])


@icon("module_greetfarewell")
def _(d):
    line(d, [(250, 80), (110, 80), (110, 432), (250, 432)])
    line(d, [(200, 256), (430, 256)])
    line(d, [(350, 176), (430, 256), (350, 336)])


@icon("module_leveling")
def _(d):
    star(d, (256, 150), 105)
    rr(d, (80, 300, 432, 440), 35)
    line(d, [(160, 300), (160, 250)])
    line(d, [(352, 300), (352, 250)])


@icon("module_music")
def _(d):
    circ(d, (170, 370), 70, fill=COL)
    line(d, [(235, 370), (235, 90), (400, 140), (400, 190)])
    circ(d, (330, 300), 0)


@icon("module_lastfm")
def _(d):
    arc(d, (90, 80, 422, 412), 180, 360)
    rr(d, (80, 270, 170, 420), 30, fill=COL)
    rr(d, (342, 270, 432, 420), 30, fill=COL)


@icon("module_giveaways")
def _(d):
    rr(d, (80, 220, 432, 440), 30)
    rr(d, (60, 150, 452, 225), 25)
    line(d, [(256, 150), (256, 440)])
    arc(d, (130, 40, 256, 160), 90, 360)
    arc(d, (256, 40, 382, 160), 180, 450)


@icon("module_voicemaster")
def _(d):
    rr(d, (190, 50, 322, 270), 66)
    arc(d, (120, 150, 392, 380), 0, 180)
    line(d, [(256, 380), (256, 450)])
    line(d, [(180, 455), (332, 455)])


@icon("module_suggestions")
def _(d):
    circ(d, (256, 205), 120)
    line(d, [(205, 330), (205, 385)])
    line(d, [(307, 330), (307, 385)])
    line(d, [(215, 435), (297, 435)])
    for a in (-150, -90, -30, 210, 150):
        pass
    for dx, dy in ((-190, -60), (190, -60), (0, -215)):
        line(d, [(256 + dx * 0.85, 205 + dy * 0.85), (256 + dx, 205 + dy)], 22)


@icon("module_feedback")
def _(d):
    rr(d, (50, 120, 350, 330), 55)
    line(d, [(110, 330), (110, 400), (175, 330)])
    star(d, (380, 150), 75)
    rr(d, (330, 240, 462, 360), 40)


@icon("module_staff")
def _(d):
    rr(d, (90, 60, 340, 440), 40)
    circ(d, (215, 190), 45)
    arc(d, (150, 250, 280, 380), 180, 360)
    line(d, [(330, 420), (440, 250), (470, 270), (360, 440), (320, 450), (330, 420)], 22)


@icon("module_tickets")
def _(d):
    line(d, [(70, 170), (442, 170), (442, 230), (415, 256), (442, 282), (442, 342), (70, 342), (70, 282), (97, 256), (70, 230), (70, 170)])
    for y in (200, 256, 312):
        line(d, [(330, y), (330, y + 1)], 20)


@icon("module_automation")
def _(d):
    circ(d, (256, 256), 60)
    for k in range(8):
        a = k * math.pi / 4
        line(d, [(256 + 95 * math.cos(a), 256 + 95 * math.sin(a)), (256 + 130 * math.cos(a), 256 + 130 * math.sin(a))], 30)
    arc(d, (50, 50, 462, 462), 200, 330, 26)
    arc(d, (50, 50, 462, 462), 20, 150, 26)


@icon("module_utility")
def _(d):
    line(d, [(110, 110), (400, 400)], 40)
    line(d, [(400, 110), (110, 400)], 40)
    circ(d, (110, 110), 50)
    rr(d, (360, 360, 450, 450), 20)


@icon("module_autopost")
def _(d):
    rr(d, (60, 130, 360, 400), 40)
    circ(d, (140, 215), 24, fill=COL)
    line(d, [(70, 380), (170, 290), (240, 350), (300, 270), (350, 330)], 24)
    line(d, [(420, 340), (420, 190)])
    line(d, [(370, 235), (420, 185), (470, 235)])


@icon("module_selfrole")
def _(d):
    circ(d, (190, 150), 70)
    arc(d, (50, 250, 330, 530), 180, 360)
    circ(d, (370, 360), 90, fill=(0, 0, 0, 255))
    line(d, [(370, 315), (370, 405)], 24)
    line(d, [(325, 360), (415, 360)], 24)


@icon("module_tracking")
def _(d):
    rr(d, (50, 70, 360, 330), 50)
    for x, h in ((120, 80), (185, 130), (250, 100)):
        line(d, [(x, 290), (x, 290 - h)], 30)
    circ(d, (360, 330), 60)
    line(d, [(405, 375), (455, 430)])


@icon("module_roleplay")
def _(d):
    rr(d, (50, 150, 462, 420), 50)
    rr(d, (95, 195, 330, 375), 25, w=22)
    circ(d, (395, 245), 16, fill=COL)
    circ(d, (395, 320), 16, fill=COL)
    line(d, [(180, 150), (256, 80)])
    line(d, [(330, 150), (256, 80)])


@icon("module_liveleaderboard")
def _(d):
    rr(d, (70, 290, 190, 440), 12)
    rr(d, (190, 220, 322, 440), 12)
    rr(d, (322, 320, 442, 440), 12)
    star(d, (256, 120), 70)


@icon("module_misc")
def _(d):
    rr(d, (70, 70, 442, 442), 80)
    arc(d, (170, 130, 342, 280), 180, 400)
    line(d, [(300, 255), (256, 300), (256, 330)])
    circ(d, (256, 385), 4, fill=COL)


@icon("module_imagememetools")
def _(d):
    rr(d, (50, 80, 400, 380), 45)
    circ(d, (140, 165), 26, fill=COL)
    line(d, [(60, 360), (170, 250), (250, 330), (320, 250), (390, 330)], 24)
    circ(d, (390, 370), 80, fill=(0, 0, 0, 255))
    circ(d, (365, 355), 8, fill=COL)
    circ(d, (415, 355), 8, fill=COL)
    arc(d, (345, 350, 435, 420), 20, 160, 18)


# ---------------- music buttons
@icon("btn_prev")
def _(d):
    line(d, [(120, 110), (120, 400)], 40)
    tri(d, [(400, 100), (400, 412), (170, 256)])


@icon("btn_next")
def _(d):
    line(d, [(392, 110), (392, 400)], 40)
    tri(d, [(112, 100), (112, 412), (342, 256)])


@icon("btn_play")
def _(d):
    tri(d, [(130, 80), (130, 432), (430, 256)])


@icon("btn_pause")
def _(d):
    circ(d, (256, 256), 200, fill=COL)
    d.rounded_rectangle((190, 170, 238, 342), 14, fill=(0, 0, 0, 255))
    d.rounded_rectangle((274, 170, 322, 342), 14, fill=(0, 0, 0, 255))


@icon("btn_restart")
def _(d):
    arc(d, (60, 60, 452, 452), 40, 330, 34)
    tri(d, [(400, 30), (470, 150), (330, 150)])
    tri(d, [(215, 185), (215, 330), (330, 257)])


@icon("btn_more")
def _(d):
    for x in (110, 256, 402):
        circ(d, (x, 256), 36, fill=COL)


@icon("btn_stop")
def _(d):
    line(d, [(110, 110), (402, 402)], 44)
    line(d, [(402, 110), (110, 402)], 44)


@icon("btn_queue")
def _(d):
    line(d, [(60, 130), (452, 130)], 36)
    line(d, [(60, 256), (340, 256)], 36)
    line(d, [(60, 382), (210, 382)], 36)


@icon("btn_lyrics")
def _(d):
    circ(d, (170, 370), 70, fill=COL)
    line(d, [(235, 370), (235, 90), (400, 140), (400, 190)])


@icon("btn_add")
def _(d):
    circ(d, (256, 256), 200)
    line(d, [(256, 160), (256, 352)], 36)
    line(d, [(160, 256), (352, 256)], 36)


@icon("btn_search")
def _(d):
    circ(d, (220, 220), 130)
    line(d, [(315, 315), (440, 440)], 44)


@icon("btn_similar")
def _(d):
    rr(d, (50, 50, 462, 462), 110, fill=COL)
    dk = (0, 0, 0, 255)
    d.ellipse((140, 290, 230, 380), fill=dk)
    d.line([(222, 335), (222, 150), (350, 185), (350, 225)], fill=dk, width=34, joint="curve")


@icon("btn_like")
def _(d):
    pts = [(256, 440), (80, 250), (80, 170), (140, 105), (210, 115), (256, 170), (302, 115), (372, 105), (432, 170), (432, 250), (256, 440)]
    d.line(pts, fill=COL, width=30, joint="curve")


@icon("btn_liked")
def _(d):
    rr(d, (50, 50, 462, 462), 110, fill=COL)
    pts = [(256, 400), (120, 250), (120, 190), (165, 140), (215, 147), (256, 195), (297, 147), (347, 140), (392, 190), (392, 250)]
    d.polygon(pts, fill=(0, 0, 0, 255))


@icon("btn_history")
def _(d):
    for k in range(0, 360, 30):  # dotted gol
        a = math.radians(k)
        circ(d, (256 + 195 * math.cos(a), 256 + 195 * math.sin(a)), 14, fill=COL, w=1)
    line(d, [(256, 140), (256, 256), (340, 300)], 30)


@icon("btn_volume")
def _(d):
    d.polygon([(70, 190), (160, 190), (270, 90), (270, 422), (160, 322), (70, 322)], fill=COL)
    arc(d, (230, 170, 400, 342), -50, 50, 30)
    arc(d, (230, 110, 460, 402), -50, 50, 30)


@icon("btn_loop")
def _(d):  # original mein slider jaisa icon tha
    rr(d, (60, 190, 452, 322), 66)
    d.ellipse((90, 220, 150, 290), fill=COL)
    d.rounded_rectangle((190, 215, 410, 295), 36, fill=(120, 120, 130, 255))


@icon("btn_shuffle")
def _(d):
    line(d, [(60, 150), (190, 150), (330, 360), (440, 360)])
    line(d, [(60, 360), (190, 360), (330, 150), (440, 150)])
    tri(d, [(400, 100), (480, 150), (400, 200)])
    tri(d, [(400, 310), (480, 360), (400, 410)])


@icon("misc_star")
def _(d):
    d.polygon([(256 + (R := 220 if k % 2 == 0 else 100) * math.cos(-math.pi / 2 + k * math.pi / 5),
                270 + R * math.sin(-math.pi / 2 + k * math.pi / 5)) for k in range(10)], fill=(255, 196, 40, 255))


# ---------------- developer panel icons
@icon("panel_info")
def _(d):
    circ(d, (256, 256), 200)
    line(d, [(256, 240), (256, 360)], 44)
    line(d, [(256, 150), (256, 152)], 52)


@icon("panel_control")
def _(d):
    for y, x in ((130, 330), (256, 170), (382, 300)):
        line(d, [(70, y), (442, y)])
        circ(d, (x, y), 42, fill=COL)


@icon("panel_ext")
def _(d):
    for x, y in ((80, 80), (280, 80), (80, 280), (280, 280)):
        rr(d, (x, y, x + 150, y + 150), 30)


@icon("panel_code")
def _(d):
    line(d, [(170, 130), (60, 256), (170, 382)])
    line(d, [(342, 130), (452, 256), (342, 382)])
    line(d, [(290, 100), (222, 412)])


@icon("panel_db")
def _(d):
    d.ellipse((100, 60, 412, 180), outline=COL, width=STROKE)
    for y in (190, 300):
        arc(d, (100, y, 412, y + 120), 0, 180)
    line(d, [(115, 120), (115, 360)])
    line(d, [(397, 120), (397, 360)])


@icon("panel_guild")
def _(d):
    circ(d, (256, 256), 200)
    d.ellipse((166, 56, 346, 456), outline=COL, width=STROKE)
    line(d, [(60, 256), (452, 256)])


@icon("panel_user")
def _(d):
    circ(d, (256, 160), 90)
    arc(d, (90, 290, 422, 590), 180, 360)


@icon("panel_blacklist")
def _(d):
    circ(d, (256, 256), 200, 44)
    line(d, [(120, 120), (392, 392)], 44)


@icon("panel_security")
def _(d):
    line(d, [(256, 60), (100, 110), (100, 250), (256, 455), (412, 250), (412, 110), (256, 60)])
    line(d, [(180, 250), (235, 305), (335, 195)])


@icon("panel_emoji")
def _(d):
    circ(d, (256, 256), 200)
    line(d, [(190, 195), (190, 197)], 52)
    line(d, [(322, 195), (322, 197)], 52)
    arc(d, (150, 160, 362, 380), 25, 155)


@icon("panel_misc")
def _(d):
    rr(d, (70, 170, 442, 420), 40)
    rr(d, (180, 90, 332, 180), 30)
    line(d, [(70, 280), (442, 280)])


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, fn in ICONS.items():
        im = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        fn(ImageDraw.Draw(im))
        im.resize((96, 96), Image.LANCZOS).save(os.path.join(OUT, f"{name}.png"))
    print(f"{len(ICONS)} icons -> {os.path.abspath(OUT)}")


if __name__ == "__main__":
    main()
