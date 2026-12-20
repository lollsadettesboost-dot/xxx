"""Convert image data for Discord emoji and sticker uploads."""
import io

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

MAX_INPUT = 8_000_000
MAX_FRAMES = 100


def _image(data):
    if not data or len(data) > MAX_INPUT:
        raise ValueError('The image is empty or too large.')
    try:
        image = Image.open(io.BytesIO(data))
        if image.width * image.height > 16_000_000:
            raise ValueError('The image dimensions are too large.')
        if getattr(image, 'n_frames', 1) > MAX_FRAMES:
            raise ValueError('The animation has too many frames.')
        return image
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError('This image format is not supported.') from exc


def _fit(frame, size):
    frame = ImageOps.contain(frame.convert('RGBA'), (size, size), Image.Resampling.LANCZOS)
    canvas = Image.new('RGBA', (size, size))
    canvas.alpha_composite(frame, ((size-frame.width)//2, (size-frame.height)//2))
    return canvas


def to_sticker(data):
    image = _image(data)
    frames, durations = [], []
    for frame in ImageSequence.Iterator(image):
        frames.append(_fit(frame, 320))
        durations.append(max(20, int(frame.info.get('duration', image.info.get('duration', 100)) or 100)))
    output = io.BytesIO()
    frames[0].save(output, 'PNG', save_all=len(frames) > 1, append_images=frames[1:],
                   duration=durations, loop=image.info.get('loop', 0))
    result = output.getvalue()
    if len(result) > 512_000:
        raise ValueError('The converted sticker exceeds Discord’s size limit.')
    return result


def to_emoji(data):
    image = _image(data)
    frames, durations = [], []
    for frame in ImageSequence.Iterator(image):
        rgba = _fit(frame, 128)
        durations.append(max(20, int(frame.info.get('duration', image.info.get('duration', 100)) or 100)))
        if getattr(image, 'n_frames', 1) > 1:
            alpha = rgba.getchannel('A')
            indexed = rgba.convert('RGB').quantize(colors=255, method=Image.Quantize.MEDIANCUT)
            indexed.paste(255, mask=alpha.point(lambda a: 255 if a < 128 else 0))
            indexed.info['transparency'] = 255
            frames.append(indexed)
        else:
            frames.append(rgba)
    output = io.BytesIO()
    if len(frames) > 1:
        frames[0].save(output, 'GIF', save_all=True, append_images=frames[1:], duration=durations,
                       loop=image.info.get('loop', 0), transparency=255, disposal=2)
    else:
        frames[0].save(output, 'PNG')
    result = output.getvalue()
    if len(result) > 256_000:
        raise ValueError('The converted emoji exceeds Discord’s size limit.')
    return result


def to_gif(data):
    """Convert an image or animation to a bounded-size GIF."""
    image = _image(data)
    frames, durations = [], []
    for frame in ImageSequence.Iterator(image):
        rgba = frame.convert('RGBA')
        rgba.thumbnail((512, 512), Image.Resampling.LANCZOS)
        alpha = rgba.getchannel('A')
        indexed = rgba.convert('RGB').quantize(colors=255, method=Image.Quantize.MEDIANCUT)
        indexed.paste(255, mask=alpha.point(lambda value: 255 if value < 128 else 0))
        indexed.info['transparency'] = 255
        frames.append(indexed)
        durations.append(max(20, int(frame.info.get('duration', image.info.get('duration', 100)) or 100)))
    output = io.BytesIO()
    frames[0].save(output, 'GIF', save_all=len(frames) > 1, append_images=frames[1:], duration=durations if len(frames) > 1 else durations[0],
                   loop=image.info.get('loop', 0), transparency=255, disposal=2)
    result = output.getvalue()
    if len(result) > 8_000_000:
        raise ValueError('The converted GIF is too large.')
    return result
