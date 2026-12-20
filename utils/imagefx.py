"""Additional local image effects from the source bot."""
import colorsys
import math

from PIL import Image, ImageChops, ImageFilter, ImageOps


def blocks(image):
    w, h = image.size
    small = image.resize((max(1, w // 14), max(1, h // 14)), Image.Resampling.NEAREST)
    return small.resize((w, h), Image.Resampling.NEAREST)


def _posterize(image, levels):
    rgb = image.convert('RGB')
    table = [round(round(i * (levels - 1) / 255) * 255 / (levels - 1)) for i in range(256)]
    rgb = rgb.point(table * 3).convert('RGBA')
    rgb.putalpha(image.getchannel('A'))
    return rgb


def painting(image):
    return _posterize(image, 6).filter(ImageFilter.GaussianBlur(2))


def bevel(image):
    rgb = image.convert('RGB').filter(ImageFilter.Kernel((3, 3), [-2, -1, 0, -1, 1, 1, 0, 1, 2], scale=1)).convert('RGBA')
    rgb.putalpha(image.getchannel('A'))
    return rgb


def cartoon(image):
    edges = ImageOps.grayscale(image.convert('RGB')).filter(ImageFilter.Kernel((3, 3), [-1, -1, -1, -1, 8, -1, -1, -1, -1], scale=1))
    mask = edges.point(lambda p: 255 if p > 40 else 0)
    result = _posterize(image, 5)
    result.paste((0, 0, 0, 255), mask=mask)
    result.putalpha(image.getchannel('A'))
    return result


def halfinvert(image):
    result = image.copy()
    half = image.width // 2
    if half:
        left = image.crop((0, 0, half, image.height))
        rgb = ImageOps.invert(left.convert('RGB')).convert('RGBA')
        rgb.putalpha(left.getchannel('A'))
        result.paste(rgb, (0, 0))
    return result


def _dither(image, levels):
    matrix = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
    step = 255 / (levels - 1)
    result = image.copy()
    pixels = result.load()
    for y in range(image.height):
        for x in range(image.width):
            r, g, b, a = pixels[x, y]
            threshold = (matrix[y % 4][x % 4] / 16 - .5) * step
            quantize = lambda c: max(0, min(255, round(math.floor((c + threshold) / step + .5) * step)))
            pixels[x, y] = (quantize(r), quantize(g), quantize(b), a)
    return result


def dither(image):
    return _dither(image, 4)


def bayer(image):
    return _dither(image, 3)


def gameboy(image):
    palette = ((15, 56, 15), (48, 98, 48), (139, 172, 15), (155, 188, 15))
    lum = ImageOps.grayscale(image.convert('RGB'))
    channels = [lum.point([palette[3 - min(3, x // 64)][c] for x in range(256)]) for c in range(3)]
    return Image.merge('RGBA', (*channels, image.getchannel('A')))


def anaglyph(image):
    r, g, b, a = image.split()
    def shift(channel, n):
        # Extend edge pixels instead of wrapping around.
        out = ImageChops.offset(channel, n, 0)
        count = min(abs(n), channel.width)
        if count:
            edge = channel.crop((0 if n > 0 else channel.width - 1, 0, 1 if n > 0 else channel.width, channel.height))
            out.paste(edge.resize((count, channel.height)), (0 if n > 0 else channel.width - count, 0))
        return out
    return Image.merge('RGBA', (shift(r, -6), g, shift(b, 6), a))


def stereo(image):
    result = image.copy()
    ghost = image.copy()
    ghost.putalpha(ghost.getchannel('A').point(lambda a: round(a * .45)))
    result.alpha_composite(ghost, (12, 0))
    return result


def neon(image):
    edges = ImageOps.grayscale(image.convert('RGB')).filter(ImageFilter.Kernel((3, 3), [-1, -1, -1, -1, 8, -1, -1, -1, -1], scale=1))
    result = Image.new('RGBA', image.size, (0, 0, 0, 255))
    src, dst = edges.load(), result.load()
    for y in range(image.height):
        for x in range(image.width):
            lum = src[x, y]
            if lum >= 24:
                r, g, b = colorsys.hsv_to_rgb((x * 2 % 360) / 360, 1, min(1, lum / 150))
                dst[x, y] = (round(r * 255), round(g * 255), round(b * 255), 255)
    return result


EFFECTS = {
    'blocks': blocks, 'painting': painting, 'bevel': bevel, 'cartoon': cartoon,
    'halfinvert': halfinvert, 'dither': dither, 'bayer': bayer, 'gameboy': gameboy,
    '3d': anaglyph, 'stereo': stereo, 'neon': neon,
}


def _noise(seed):
    value = math.sin(seed * 12.9898) * 43758.5453
    return value - math.floor(value)


def _remap(image, fn):
    width, height = image.size
    source = image.load()
    result = Image.new('RGBA', image.size)
    target = result.load()
    for y in range(height):
        for x in range(width):
            sx, sy = fn(x, y, width, height)
            sx = max(0, min(width - 1, math.floor(sx + .5)))
            sy = max(0, min(height - 1, math.floor(sy + .5)))
            target[x, y] = source[sx, sy]
    return result


def _wave(ax, fy, ay, fx, phase=0):
    return lambda x, y, w, h: (x + ax * math.sin(y * fy + phase), y + ay * math.sin(x * fx + phase))


def _swirl(strength, grow=False):
    def sample(x, y, w, h):
        cx, cy = w / 2, h / 2
        dx, dy = x - cx, y - cy
        radius = math.hypot(dx, dy)
        max_radius = math.hypot(cx, cy) or 1
        t = radius / max_radius if grow else 1 - radius / max_radius
        angle = math.atan2(dy, dx) + strength * max(0, t)
        return cx + radius * math.cos(angle), cy + radius * math.sin(angle)
    return sample


def _barrel(strength):
    def sample(x, y, w, h):
        cx, cy = w / 2, h / 2
        nx, ny = (x - cx) / cx, (y - cy) / cy
        factor = 1 + strength * (nx * nx + ny * ny)
        return cx + nx * factor * cx, cy + ny * factor * cy
    return sample


def _kaleido(slices):
    def sample(x, y, w, h):
        cx, cy = w / 2, h / 2
        dx, dy = x - cx, y - cy
        radius = math.hypot(dx, dy)
        segment = 2 * math.pi / slices
        angle = math.atan2(dy, dx) % segment
        if angle > segment / 2:
            angle = segment - angle
        return cx + radius * math.cos(angle), cy + radius * math.sin(angle)
    return sample


def _jitter(x, y, w, h):
    bx, by = x // 24, y // 24
    return (x + (_noise(bx * 928.3 + by * 17.7 + 1) - .5) * 14,
            y + (_noise(bx * 12.9 + by * 331.1 + 100) - .5) * 14)


def _tunnel(x, y, w, h):
    cx, cy = w / 2, h / 2
    dx, dy = x - cx, y - cy
    radius = (math.hypot(dx, dy) * 3) % (math.hypot(cx, cy) or 1)
    angle = math.atan2(dy, dx)
    return cx + radius * math.cos(angle), cy + radius * math.sin(angle)


def _tiles(x, y, w, h):
    tw, th = max(1, w // 3), max(1, h // 3)
    lx, ly = x % tw, y % th
    if x // tw % 2:
        lx = tw - 1 - lx
    if y // th % 2:
        ly = th - 1 - ly
    return lx, ly


def _flush(x, y, w, h):
    cx, cy = w / 2, h * .85
    dx, dy = x - cx, y - cy
    radius = math.hypot(dx, dy)
    pull = max(0, 1 - radius / ((math.hypot(cx, h) or 1) * .6))
    angle, rr = math.atan2(dy, dx) + pull * 4, radius * (1 - pull * .5)
    return cx + rr * math.cos(angle), cy + rr * math.sin(angle)


def _liquefy(x, y, w, h):
    sx, sy = x, y
    for i in range(3):
        cx, cy = _noise(i * 3.1) * w, _noise(i * 7.7) * h
        strength, radius = 1.5 + _noise(i * 11) * 1.5, 60 + _noise(i * 17) * 60
        dx, dy = sx - cx, sy - cy
        r = math.hypot(dx, dy)
        if r < radius:
            angle = math.atan2(dy, dx) + (1 - r / radius) * strength
            sx, sy = cx + r * math.cos(angle), cy + r * math.sin(angle)
    return sx, sy


_REMAPS = {
    'earthquake': _jitter, 'boil': _wave(10, .025, 10, .02, 1.3),
    'fall': lambda x, y, w, h: (x, max(0, y - (_noise(x * .13) * .5 + .5) * h * .4 * (y / h))),
    'flush': _flush, 'melt': lambda x, y, w, h: (x, y * (1 - y / h * .3) - _noise(x * .07) * h * .5 * (y / h)),
    'liquefy': _liquefy, 'warp': _wave(14, .03, 6, .06), 'wiggle': _wave(8, .15, 8, .15, .7),
    'phase': lambda x, y, w, h: (x + 10 * math.sin(y * .08) + 4 * math.sin(y * .31), y),
    'spin': _swirl(3.2), 'dizzy': _swirl(-3.5, True), 'fan': _swirl(2.8, True), 'globe': _barrel(.6),
    'magnify': lambda x, y, w, h: (w / 2 + (x - w / 2) / 1.8, h / 2 + (y - h / 2) / 1.8),
    'shear': lambda x, y, w, h: (x + .35 * (y - h / 2), y),
    'stretch': lambda x, y, w, h: (x, h / 2 + (y - h / 2) / 1.6),
    'tunnel': _tunnel, 'endless': _kaleido(10), 'pyramid': _kaleido(4), 'tiles': _tiles,
}
EFFECTS.update({name: (lambda image, fn=fn: _remap(image, fn)) for name, fn in _REMAPS.items()})
EFFECTS['laundry'] = lambda image: _remap(image, _swirl(2.4)).filter(ImageFilter.GaussianBlur(2))
EFFECTS['optics'] = lambda image: anaglyph(_remap(image, _barrel(.35)))


def _colour_fx(image, transform):
    result = image.copy()
    pixels = result.load()
    for y in range(image.height):
        for x in range(image.width):
            pixels[x, y] = transform(*pixels[x, y], x, y, image.width, image.height)
    return result


def _lsd(r, g, b, a, x, y, w, h):
    hue, saturation, value = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    red, green, blue = colorsys.hsv_to_rgb((hue + (x + y) * .9 / 360) % 1, min(1, saturation * 1.3 + .2), value)
    return int(red * 255), int(green * 255), int(blue * 255), a


def _bomb(r, g, b, a, x, y, w, h):
    distance = math.hypot((x - w / 2) / (w / 2), (y - h / 2) / (h / 2))
    flash = max(0, 1 - distance * 1.3)
    vignette = max(.2, 1 - (distance - .8) * 2) if distance > .8 else 1
    return tuple(min(255, int((c + flash * boost) * vignette)) for c, boost in zip((r, g, b), (180, 150, 90))) + (a,)


def _shine(r, g, b, a, x, y, w, h):
    band = math.exp(-(((x + y) / (w + h) - .5) * 10) ** 2)
    return tuple(min(255, int(c * (1 + band * .9))) for c in (r, g, b)) + (a,)


def _ripped(r, g, b, a, x, y, w, h):
    edge = h - math.floor(_noise(x * .5) * h * .2 + .5)
    return r, g, b, 0 if y > edge else a


def _shred(x, y, w, h):
    start = (x // 14) * 14
    if x - start == 13:
        return x, y
    offset = math.floor((_noise(start * .3) - .5) * h * .25 + .5)
    return x, y - offset


def _slice(x, y, w, h):
    band = max(1, math.floor(h / 6 + .5))
    sign = 1 if y // band % 2 == 0 else -1
    offset = math.floor(sign * band * .4 + .5)
    return x - offset, y


def _layers(image):
    result = image.copy()
    ghost = image.copy()
    ghost.putalpha(ghost.getchannel('A').point(lambda a: round(a * .45)))
    result.alpha_composite(ghost, (10, 6))
    result.alpha_composite(ghost, (20, 12))
    return result


def _plank(image):
    w, h = image.size
    thin_height = max(2, math.floor(h * .12 + .5))
    thin = image.resize((w, thin_height))
    canvas = Image.new('RGBA', image.size)
    canvas.alpha_composite(thin, (0, math.floor((h - thin_height) / 2 + .5)))
    return canvas


def _infinity(image):
    result = image.copy()
    layer = image.copy()
    for _ in range(5):
        w = max(1, math.floor(layer.width * .62 + .5))
        h = max(1, math.floor(layer.height * .62 + .5))
        layer = layer.resize((w, h))
        result.alpha_composite(layer, (math.floor((image.width - w) / 2 + .5), math.floor((image.height - h) / 2 + .5)))
    return result


EFFECTS.update({
    'lsd': lambda image: _colour_fx(image, _lsd),
    'bomb': lambda image: _colour_fx(image, _bomb),
    'shine': lambda image: _colour_fx(image, _shine),
    'ripped': lambda image: _colour_fx(image, _ripped),
    'shred': lambda image: _remap(image, _shred),
    'slice': lambda image: _remap(image, _slice),
    'drip': lambda image: _remap(image, lambda x, y, w, h: (x, y - (_noise(x * .37) * h * .5 * (y / h) if _noise(x * .2) > .7 else 0))),
    'layers': _layers, 'plank': _plank, 'infinity': _infinity,
})


def _overlay(image, painter):
    from PIL import ImageDraw
    overlay = Image.new('RGBA', image.size)
    painter(ImageDraw.Draw(overlay), image.width, image.height)
    result = image.copy()
    result.alpha_composite(overlay)
    return result


def _rain(image):
    dim = _colour_fx(image, lambda r, g, b, a, x, y, w, h: (int(r * .8), int(g * .8), int(b * .9), a))
    def paint(draw, w, h):
        for i in range(80):
            x, y = round(_noise(i * 3.7) * w), round(_noise(i * 8.1) * h)
            length = 6 + round(_noise(i * 13) * 14)
            draw.line((x, y, x - 4, y + length), fill=(180, 200, 255, 140), width=1)
    return _overlay(dim, paint)


def _cracks(image, count=4, segments=10, color=(15, 15, 15, 200), distance=40):
    def paint(draw, w, h):
        for i in range(count):
            x, y = _noise(i * 2.1) * w, _noise(i * 5.5) * h
            for step in range(segments):
                nx = x + (_noise(i * 20 + step) - .5) * distance
                ny = y + (_noise(i * 30 + step) - .5) * distance
                draw.line((round(x), round(y), round(nx), round(ny)), fill=color, width=2)
                x, y = nx, ny
    return _overlay(image, paint)


def _lines(image, knit=False):
    def paint(draw, w, h):
        for i in range(-h, w, 6 if knit else 5):
            draw.line((i, 0, i + h, h), fill=(0, 0, 0, 35 if knit else 60))
            if knit:
                draw.line((i + h, 0, i, h), fill=(255, 255, 255, 35))
    return _overlay(image, paint)


def _pattern(image):
    def paint(draw, w, h):
        for y in range(0, h, 16):
            for x in range(0, w, 16):
                draw.line((x, y + 8, x + 8, y, x + 16, y + 8), fill=(255, 255, 255, 50))
    return _overlay(image, paint)


def _matrix(image):
    def colour(r, g, b, a, x, y, w, h):
        lum = (r + g + b) / 3
        return int(lum * .15), min(255, int(lum * .9 + 30)), int(lum * .15), a
    def paint(draw, w, h):
        for c in range(w // 10):
            if _noise(c * 7.7) < .5:
                continue
            x = math.floor(c * 10 + _noise(c * 3.1) * 6)
            length = math.floor(h * (.3 + _noise(c * 9.9) * .7))
            y = math.floor(_noise(c * 5.3) * (h - length))
            draw.line((x, y, x, y + length), fill=(60, 255, 90, 90), width=2)
    return _overlay(_colour_fx(image, colour), paint)


def _lamp(r, g, b, a, x, y, w, h):
    distance = math.hypot((x - w / 2) / w, (y - h * .25) / h)
    value = max(.15, 1 - distance * 1.6)
    return int(r * value), int(g * value), int(b * value), a


def _cinema(image):
    def paint(draw, w, h):
        bar = math.floor(h * .12 + .5)
        if bar:
            draw.rectangle((0, 0, w, bar - 1), fill=(0, 0, 0, 255))
            draw.rectangle((0, h - bar, w, h), fill=(0, 0, 0, 255))
    return _overlay(image, paint)


def _poly(image):
    result = image.copy()
    for cy in range(0, image.height, 18):
        for cx in range(0, image.width, 18):
            region = image.crop((cx, cy, min(image.width, cx + 18), min(image.height, cy + 18)))
            averaged = region.convert('RGB').resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
            solid = Image.new('RGB', region.size, averaged).convert('RGBA')
            solid.putalpha(region.getchannel('A'))
            result.paste(solid, (cx, cy))
    return result


def _fire(image):
    def colour(r, g, b, a, x, y, w, h):
        height = math.floor(h * .4 + .5)
        if not height or y < h - height:
            return r, g, b, a
        t = (y - (h - height)) / height
        n = _noise(x * .15 + y * .05)
        if n >= .35 + t * .4:
            return r, g, b, a
        opacity = round(120 * t) / 255
        return (int(r * (1-opacity) + 255 * opacity), int(g * (1-opacity) + (120+n*100)*opacity),
                int(b * (1-opacity) + 20*n*opacity), min(255, a + round(120*t)))
    return _colour_fx(image, colour)


EFFECTS.update({
    'rain': _rain, 'cracks': _cracks, 'knit': lambda image: _lines(image, True), 'lines': _lines,
    'pattern': _pattern, 'matrix': _matrix, 'lamp': lambda image: _colour_fx(image, _lamp),
    'cinema': _cinema, 'poly': _poly, 'fire': _fire,
})


def _circles(image, mode):
    if mode == 'soap':
        image = image.filter(ImageFilter.GaussianBlur(4))
    elif mode == 'paparazzi':
        image = _colour_fx(image, lambda r, g, b, a, x, y, w, h: (int(r*.7), int(g*.7), int(b*.7), a))
    elif mode == 'cow':
        image = _colour_fx(image, lambda r, g, b, a, x, y, w, h: (min(255, int((r+g+b)/3*.3+200)),) * 3 + (a,))
    def paint(draw, w, h):
        if mode == 'soap':
            for i in range(8):
                x, y, r = round(_noise(i*4.4)*w), round(_noise(i*8.8)*h), 6+round(_noise(i*13)*18)
                draw.ellipse((x-r, y-r, x+r, y+r), fill=(255,255,255,60))
                x, y, r = x-round(r*.3), y-round(r*.3), round(r*.3)
                draw.ellipse((x-r, y-r, x+r, y+r), fill=(255,255,255,140))
        elif mode == 'paparazzi':
            for i in range(6):
                x, y, r = round(_noise(i*5.1)*w), round(_noise(i*9.3)*h), 10+round(_noise(i)*8)
                draw.ellipse((x-r, y-r, x+r, y+r), fill=(255,255,255,210))
        else:
            for i in range(14):
                x, y, r = round(_noise(i*3.3)*w), round(_noise(i*7.7)*h), 10+round(_noise(i*11)*26)
                draw.ellipse((x-r, y-r, x+r, y+r), fill=(25,20,20,220))
                x, y, r = x+round(r*.6), y-round(r*.4), round(r*.5)
                draw.ellipse((x-r, y-r, x+r, y+r), fill=(25,20,20,200))
    return _overlay(image, paint)


def _hearts(image):
    def paint(draw, w, h):
        for i in range(7):
            cx, cy, size = round(_noise(i*2.2)*w), round(_noise(i*6.6)*h), 6+round(_noise(i*9)*10)
            for ty in range(-size, size+1):
                y = -ty / size
                for tx in range(-size, size+1):
                    x = tx / size
                    if (x*x+y*y-1)**3 - x*x*y*y*y <= 0:
                        draw.point((cx+tx, cy+ty), fill=(235,70,120,220))
    return _overlay(image, paint)


def _shock(image):
    def paint(draw, w, h):
        for i in range(10):
            x, y = _noise(i*3.3)*w, _noise(i*7.1)*h
            for step in range(6):
                nx, ny = x+(_noise(i*13+step)-.5)*60, y+(_noise(i*19+step)-.5)*60
                draw.line((round(x), round(y), round(nx), round(ny)), fill=(255,255,255,220), width=2)
                x, y = nx, ny
    return _overlay(image, paint)


def _halftone(image, cell=10, emoji=False):
    from PIL import ImageDraw, ImageStat
    result = image.copy()
    draw = ImageDraw.Draw(result)
    for y in range(0, image.height, cell):
        for x in range(0, image.width, cell):
            region = image.crop((x, y, min(x+cell, image.width), min(y+cell, image.height))).convert('RGB')
            red, green, blue = ImageStat.Stat(region).mean
            draw.rectangle((x, y, x+cell-1, y+cell-1), fill='white')
            if emoji:
                radius, color = math.floor(cell*.42), (round(red), round(green), round(blue), 255)
            else:
                radius = max(0, math.floor((1-(red+green+blue)/3/255)*cell*.55+.5))
                color = (20,20,20,255)
            if radius:
                cx, cy = x+cell//2, y+cell//2
                draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), fill=color)
    return result


def _gallery(image):
    from PIL import ImageDraw
    w, h = image.size
    pad = round(min(w,h)*.12)
    canvas = Image.new('RGBA', (w+pad*2, h+pad*2), (245,242,233,255))
    canvas.alpha_composite(image, (pad,pad))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((pad-6,pad-6,pad+w+5,pad+h+5), outline=(30,25,20,255), width=6)
    if min(canvas.size) > 8:
        draw.rectangle((4,4,canvas.width-5,canvas.height-5), outline=(120,95,55,255), width=4)
    return canvas


def _phone(image):
    from PIL import ImageDraw
    inner = ImageOps.fit(image, (300,560))
    canvas = Image.new('RGBA', (332,632), (17,17,17,255))
    canvas.alpha_composite(inner, (16,36))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((136,6,196,14), fill=(40,40,40,255))
    draw.rectangle((2,2,329,629), outline=(0,0,0,255), width=4)
    return canvas


def _billboard(image):
    from PIL import ImageDraw
    board = ImageOps.fit(image, (640,320))
    canvas = Image.new('RGBA', (680,420), (143,184,224,255))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((10,10,669,349), outline=(90,70,40,255), width=10)
    canvas.alpha_composite(board, (20,20))
    draw.rectangle((160,350,173,409), fill=(70,55,35,255))
    draw.rectangle((448,350,461,409), fill=(70,55,35,255))
    return canvas


def _plates(image):
    from PIL import ImageDraw
    size = min(image.size)
    canvas = Image.new('RGBA', (max(1, round(size*1.3)), max(1, round(size*1.6))))
    for i in range(3):
        scale = 1-i*.18
        w, h = max(1,round(size*scale)), max(1,round(size*scale*.4))
        plate = ImageOps.fit(image, (w,h))
        mask = Image.new('L', (w,h))
        ImageDraw.Draw(mask).ellipse((0,0,w-1,h-1), fill=255)
        plate.putalpha(ImageChops.multiply(plate.getchannel('A'), mask))
        canvas.alpha_composite(plate, (round((canvas.width-w)/2), round(i*h*.5)))
    return canvas


def _cube(image):
    size = min(image.size)
    face_size = max(1, round(size/1.4))
    face = ImageOps.fit(image, (face_size,face_size))
    top = _remap(face, lambda x,y,w,h: (x+(y-h)*.5,y*.6))
    left = _remap(face, lambda x,y,w,h: (x*.9,y+(w-x)*.35))
    right = _remap(face, lambda x,y,w,h: (x*.9+w*.1,y+x*.35))
    canvas = Image.new('RGBA', (face_size*2,max(1,round(face_size*1.8))))
    canvas.alpha_composite(left,(0,round(face_size*.5)))
    canvas.alpha_composite(right,(face_size,round(face_size*.5)))
    canvas.alpha_composite(top,(round(face_size*.5),0))
    return canvas


def _radiate(image):
    src = image.load()
    result = Image.new('RGBA', image.size)
    dest = result.load()
    w,h = image.size
    cx,cy = w/2,h/2
    for y in range(h):
        for x in range(w):
            sums = [0,0,0,0]
            for sample in range(10):
                t = 1-(sample/10)*.35
                sx = max(0,min(w-1,math.floor(cx+(x-cx)*t+.5)))
                sy = max(0,min(h-1,math.floor(cy+(y-cy)*t+.5)))
                for i, value in enumerate(src[sx,sy]):
                    sums[i] += value
            dest[x,y] = tuple(value//10 for value in sums)
    return result


EFFECTS.update({
    'soap': lambda image: _circles(image, 'soap'), 'paparazzi': lambda image: _circles(image, 'paparazzi'),
    'cow': lambda image: _circles(image, 'cow'), 'hearts': _hearts, 'shock': _shock,
    'print': _halftone, 'emojify': lambda image: _halftone(image, 20, True),
    'gallery': _gallery, 'phone': _phone, 'billboard': _billboard,
    'plates': _plates, 'cube': _cube, 'radiate': _radiate,
})


def _text_overlay(image, mode):
    from datetime import datetime, timezone
    from utils.rankcard import _font
    def paint(draw, w, h):
        white, black = (255,255,255,255), (0,0,0,255)
        font = _font(16)
        if mode == 'ads':
            draw.rectangle((w-90,4,w-4,26), fill=(255,204,0,230))
            draw.text((w-86,6), 'Sponsored', font=font, fill=black)
        elif mode == 'explicit':
            width = max(1,min(180,w-10))
            draw.rectangle((w-width-6,h-46,w-6,h-6), fill=black, outline=(255,40,40,255), width=3)
            draw.text((w-width+6,h-36), 'EXPLICIT', font=font, fill=white)
        elif mode == 'sensitive':
            draw.text((round(w/2-90),round(h/2-10)), 'Sensitive Content', font=font, fill=white)
        elif mode == 'captcha':
            for i in (1,2):
                draw.line((round(w*i/3),0,round(w*i/3),h), fill=(255,255,255,160), width=2)
                draw.line((0,round(h*i/3),w,round(h*i/3)), fill=(255,255,255,160), width=2)
            draw.rectangle((0,h-28,w,h), fill=(0,0,0,180))
            draw.text((6,h-26), 'Select all squares', font=font, fill=white)
            draw.rectangle((w-26,6,w-6,26), outline=white, width=2)
        elif mode == 'equations':
            for i, eq in enumerate(('E=mc²', '∫f(x)dx', 'a²+b²=c²', 'x=(-b±√Δ)/2a', 'F=ma')):
                draw.text((round(_noise(i*3.3)*max(1,w-80)),round(_noise(i*7.1)*max(1,h-24))), eq, font=font, fill=white)
        elif mode == 'ipcam':
            if w >= 8 and h >= 8:
                draw.rectangle((4,4,w-4,h-4), outline=(0,255,0,180), width=2)
            draw.text((8,8), '● REC', font=font, fill=white)
            draw.text((8,h-26), datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'), font=font, fill=white)
        elif mode == 'zonk':
            draw.text((max(4,w//2-60),h//2-20), 'ZONK', font=_font(32, True), fill=white)
    if mode == 'sensitive':
        image = image.filter(ImageFilter.GaussianBlur(18))
    return _overlay(image, paint)


def _ipcam(image):
    def colour(r,g,b,a,x,y,w,h):
        lum = (r+g+b)/3
        noise = (_noise((r+g+b+a)*.31)-.5)*30
        clamp = lambda value: max(0,min(255,int(value)))
        return clamp(lum*.1+noise),clamp(lum*.85+noise),clamp(lum*.1+noise),a
    return _text_overlay(_colour_fx(image, colour), 'ipcam')


def _tv(image):
    from PIL import ImageDraw
    w,h = image.size
    source = image.copy()
    draw = ImageDraw.Draw(source)
    for y in range(0,h,2):
        draw.line((0,y,w,y), fill=(0,0,0,60))
    def vignette(r,g,b,a,x,y,w,h):
        dx,dy = (x-w/2)/(w/2),(y-h/2)/(h/2)
        value = 1-min(1,(dx*dx+dy*dy)*.35)
        return int(r*value),int(g*value),int(b*value),a
    source = _colour_fx(source,vignette)
    pad = round(min(w,h)*.08)
    canvas = Image.new('RGBA',(w+pad*2,h+pad*2),(26,26,26,255))
    canvas.alpha_composite(source,(pad,pad))
    if min(canvas.size)>4:
        ImageDraw.Draw(canvas).rectangle((pad//2,pad//2,canvas.width-pad//2-1,canvas.height-pad//2-1),outline=(60,60,60,255),width=4)
    return canvas


def _console(image):
    from PIL import ImageDraw
    from utils.rankcard import _font
    inner = ImageOps.contain(image,(500,320))
    w,h = inner.size
    canvas = Image.new('RGBA',(w+60,h+94),(12,12,12,255))
    canvas.alpha_composite(inner,(30,30))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((30,h+38,w+30,h+56),fill=(30,30,30,255))
    draw.rectangle((30,h+38,30+round(w*.64),h+56),fill=(90,220,120,255))
    draw.text((30,6),'LOADING...',font=_font(16),fill=(255,255,255,255))
    return canvas


def _calling(image):
    from PIL import ImageDraw
    from utils.rankcard import _font
    avatar = ImageOps.fit(image,(160,160))
    mask = Image.new('L',(160,160))
    ImageDraw.Draw(mask).ellipse((0,0,159,159),fill=255)
    avatar.putalpha(ImageChops.multiply(avatar.getchannel('A'),mask))
    canvas = Image.new('RGBA',(320,560),(16,20,24,255))
    canvas.alpha_composite(avatar,(80,100))
    draw = ImageDraw.Draw(canvas)
    draw.text((90,280),'Incoming call...',font=_font(16),fill=(255,255,255,255))
    draw.ellipse((84,464,136,516),fill=(60,200,90,255))
    draw.ellipse((184,464,236,516),fill=(220,60,60,255))
    return canvas


def _wall(image):
    from PIL import ImageDraw
    w,h = image.size
    canvas = Image.new('RGBA',(w,h),(255,255,255,255))
    draw = ImageDraw.Draw(canvas)
    for y in range(0,h,18):
        offset = (y//18)%2*20
        for x in range(-40,w,40):
            shade = 140+math.floor(_noise((x+offset)*.7+y)*40)
            draw.rectangle((x+offset,y,x+offset+37,y+15),fill=(shade,90,70,255))
    framed = ImageOps.contain(image,(max(1,round(w*.7)),max(1,round(h*.7))))
    fx,fy = round((w-framed.width)/2),round((h-framed.height)/2)
    draw.rectangle((fx-8,fy-8,fx+framed.width+7,fy+framed.height+7),outline=(90,60,30,255),width=8)
    canvas.alpha_composite(framed,(fx,fy))
    return canvas


def _clock(image):
    from datetime import datetime
    def paint(draw,w,h):
        cx,cy,r = round(w*.82),round(h*.18),round(min(w,h)*.14)
        draw.ellipse((cx-r-4,cy-r-4,cx+r+4,cy+r+4),fill=(255,255,255,220))
        draw.ellipse((cx-r,cy-r,cx+r,cy+r),fill=(20,20,20,255))
        now = datetime.now()
        for fraction,length,width in (((now.hour%12)/12,.5,3),(now.minute/60,.8,2)):
            angle = fraction*2*math.pi-math.pi/2
            draw.line((cx,cy,round(cx+math.cos(angle)*r*length),round(cy+math.sin(angle)*r*length)),fill=(255,255,255,255),width=width)
    return _overlay(image,paint)


def _letters(image):
    from PIL import ImageDraw, ImageStat
    from utils.rankcard import _font
    cell,ramp = 8,' .:-=+*#%@'
    cols,rows = max(1,image.width//cell),max(1,image.height//cell)
    canvas = Image.new('RGBA',(cols*cell,rows*cell),(0,0,0,255))
    draw = ImageDraw.Draw(canvas)
    font = _font(8)
    for y in range(rows):
        for x in range(cols):
            area = image.crop((x*cell,y*cell,min(image.width,(x+1)*cell),min(image.height,(y+1)*cell))).convert('RGB')
            luminance = sum(ImageStat.Stat(area).mean)/3
            draw.text((x*cell,y*cell),ramp[min(len(ramp)-1,int(luminance/255*(len(ramp)-1)))],font=font,fill=(255,255,255,255))
    return canvas


def _zonk(image):
    def glitch(source):
        w,h = source.size
        output = source.copy()
        src,dst = source.load(),output.load()
        y = 0
        while y < h:
            height = 2+math.floor(_noise(y*3.1)*14)
            shift = math.floor((_noise(y*7.7)-.5)*40)
            channel = _noise(y*11.3)>.75
            for yy in range(y,min(h,y+height)):
                for x in range(w):
                    sx = max(0,min(w-1,x-shift))
                    r,g,b,a = src[sx,yy]
                    if channel:
                        r = src[max(0,min(w-1,x-shift*2)),yy][0]
                    dst[x,yy] = (r,g,b,a)
            y += height
        return output
    return _text_overlay(glitch(glitch(image)),'zonk')


def _logoff(image):
    from PIL import ImageDraw
    from utils.rankcard import _font
    gray = ImageOps.grayscale(image.convert('RGB')).convert('RGBA')
    gray.putalpha(image.getchannel('A').point(lambda a: round(a*.35)))
    canvas = Image.new('RGBA',image.size,(28,28,28,255))
    canvas.alpha_composite(gray)
    draw = ImageDraw.Draw(canvas)
    draw.text((round(image.width*.5-90),round(image.height/2-20)),'Session ended.',font=_font(32),fill='white')
    draw.text((round(image.width*.5-120),round(image.height/2+20)),'You have been logged off.',font=_font(16),fill='white')
    return canvas


EFFECTS.update({
    'ads': lambda image: _text_overlay(image,'ads'), 'captcha': lambda image: _text_overlay(image,'captcha'),
    'equations': lambda image: _text_overlay(image,'equations'), 'explicit': lambda image: _text_overlay(image,'explicit'),
    'sensitive': lambda image: _text_overlay(image,'sensitive'), 'ipcam': _ipcam, 'clock': _clock,
    'tv': _tv, 'console': _console, 'calling': _calling, 'wall': _wall, 'letters': _letters,
    'zonk': _zonk, 'logoff': _logoff,
})
