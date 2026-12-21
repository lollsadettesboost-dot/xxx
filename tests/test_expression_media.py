import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image
from utils.expression_media import to_emoji, to_sticker, to_gif
from utils.public_fetch import PublicResolver, TemporaryFetchError, fetch_public, is_public, validate_url


def make_image(animated=False):
    output = io.BytesIO()
    red = Image.new('RGBA', (50, 20), (255, 0, 0, 255))
    if animated:
        blue = Image.new('RGBA', (50, 20), (0, 0, 255, 255))
        red.save(output, 'GIF', save_all=True, append_images=[blue], duration=[100, 150], loop=0)
    else:
        red.save(output, 'PNG')
    return output.getvalue()


class ExpressionMediaTests(unittest.TestCase):
    def test_gif_conversion_keeps_static_and_animated_frames(self):
        for animated in (False, True):
            output = Image.open(io.BytesIO(to_gif(make_image(animated))))
            self.assertEqual(output.format, 'GIF')
            self.assertEqual(output.size, (50, 20))
            self.assertEqual(output.n_frames, 2 if animated else 1)
            if animated:
                first = output.convert('RGBA').getpixel((25, 10))
                output.seek(1)
                self.assertNotEqual(first, output.convert('RGBA').getpixel((25, 10)))

    def test_static_and_animated_dimensions_and_formats(self):
        for converter, size in ((to_sticker, (320, 320)), (to_emoji, (128, 128))):
            with self.subTest(converter=converter.__name__, animated=False):
                result = Image.open(io.BytesIO(converter(make_image())))
                self.assertEqual(result.size, size)
                self.assertEqual(result.format, 'PNG')
            with self.subTest(converter=converter.__name__, animated=True):
                result = Image.open(io.BytesIO(converter(make_image(True))))
                self.assertEqual(result.size, size)
                self.assertEqual(result.n_frames, 2)
                self.assertEqual(result.format, 'PNG' if converter is to_sticker else 'GIF')
                center = (size[0] // 2, size[1] // 2)
                first = result.convert('RGBA').getpixel(center)
                result.seek(1)
                second = result.convert('RGBA').getpixel(center)
                self.assertNotEqual(first, second)

    def test_reject_invalid_images_and_private_urls(self):
        with self.assertRaises(ValueError):
            to_sticker(b'not an image')
        for address in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '::ffff:127.0.0.1'):
            with self.subTest(address=address):
                self.assertFalse(is_public(address))
        for url in ('http://127.0.0.1/x', 'http://[::1]/', 'file:///etc/passwd', 'https://user:pass@example.com'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_url(url)
        validate_url('https://example.com/image.png')


class ResolverTests(unittest.IsolatedAsyncioTestCase):
    async def test_rate_limit_and_server_errors_are_retryable(self):
        resolver = SimpleNamespace(close=AsyncMock())
        for status in (429, 503, 404):
            response = MagicMock()
            response.__aenter__ = AsyncMock(return_value=SimpleNamespace(status=status))
            response.__aexit__ = AsyncMock(return_value=None)
            session = MagicMock()
            session.__aenter__ = AsyncMock(return_value=SimpleNamespace(get=MagicMock(return_value=response)))
            session.__aexit__ = AsyncMock(return_value=None)
            expected = TemporaryFetchError if status in (429, 503) else ValueError
            with patch('utils.public_fetch.PublicResolver', return_value=resolver), \
                 patch('utils.public_fetch.aiohttp.TCPConnector'), \
                 patch('utils.public_fetch.aiohttp.ClientSession', return_value=session):
                with self.assertRaises(expected) as error:
                    await fetch_public('https://example.com/video.mp4')
            self.assertEqual(type(error.exception), expected)

    async def test_dns_private_and_mixed_addresses_are_rejected(self):
        resolver = PublicResolver()
        resolver.delegate.resolve = AsyncMock(return_value=[{'host': '8.8.8.8'}, {'host': '127.0.0.1'}])
        try:
            with self.assertRaises(OSError):
                await resolver.resolve('example.com', 443)
        finally:
            await resolver.close()
