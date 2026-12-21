import unittest
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands
from PIL import Image

from cogs.imageextras import ImageExtras
from cogs.images import Images
from utils.imagefx import EFFECTS, anaglyph, halfinvert


class ImageEffectTests(unittest.TestCase):
    def test_effects_accept_small_transparent_images(self):
        image = Image.new('RGBA', (5, 4), (40, 80, 120, 90))
        for name, effect in EFFECTS.items():
            with self.subTest(effect=name):
                output = effect(image)
                if name not in {'gallery', 'phone', 'billboard', 'plates', 'cube', 'tv', 'console', 'calling', 'letters'}:
                    self.assertEqual(output.size, image.size)
                self.assertGreater(output.width * output.height, 0)
                self.assertEqual(output.mode, 'RGBA')

    def test_half_invert_and_anaglyph_use_expected_channels(self):
        image = Image.new('RGBA', (20, 1))
        for x in range(20):
            image.putpixel((x, 0), (x, x + 20, x + 40, 123))
        self.assertEqual(halfinvert(image).getpixel((0, 0)), (255, 235, 215, 123))
        self.assertEqual(halfinvert(image).getpixel((15, 0)), image.getpixel((15, 0)))
        self.assertEqual(anaglyph(image).getpixel((10, 0)), (16, 30, 44, 123))


class ImageCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_card_keeps_attachment_and_identifies_the_effect(self):
        from types import SimpleNamespace
        ctx = SimpleNamespace(command=SimpleNamespace(qualified_name='blur'), send=AsyncMock())
        await Images(SimpleNamespace()).send_img(ctx, Image.new('RGBA', (3, 3), 'red'))
        sent = ctx.send.await_args.kwargs
        self.assertIn('Blur', str(sent['view'].to_components()))
        self.assertIn('attachment://image.png', str(sent['view'].to_components()))
        self.assertIsNone(sent['view'].to_components()[0]['accent_color'])
        self.assertFalse(sent['allowed_mentions'].everyone)
        sent['file'].close()

    async def test_img2gif_sends_a_gif_and_uses_public_url_fetcher(self):
        import io
        from types import SimpleNamespace
        source = io.BytesIO()
        Image.new('RGBA', (10, 10), 'red').save(source, 'PNG')
        captured = []
        async def send(**kwargs):
            captured.append(kwargs['file'].fp.read())
        bot = SimpleNamespace(get_command=lambda name: object(), get_cog=lambda name: object())
        cog = ImageExtras(bot)
        ctx = SimpleNamespace(message=SimpleNamespace(attachments=[]), send=AsyncMock(side_effect=send))
        with patch('cogs.imageextras.fetch_public', AsyncMock(return_value=source.getvalue())) as fetch:
            await ImageExtras.img2gif.callback(cog, ctx, image='https://example.com/image.png')
        fetch.assert_awaited_once()
        self.assertEqual(Image.open(io.BytesIO(captured[0])).format, 'GIF')
        ctx.send.assert_awaited_once()

    async def test_commands_use_existing_image_pipeline_and_unload(self):
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none())
        image_cog = type('ImageCog', (), {'effect': AsyncMock()})()
        bot.get_cog = lambda name: image_cog if name == 'Image & Meme Tools' else None
        cog = ImageExtras(bot)
        await bot.get_command('3d').callback(object(), image='input')
        self.assertEqual(image_cog.effect.await_args.args[1], 'input')
        await cog.cog_unload()
        self.assertIsNone(bot.get_command('3d'))
        await bot.close()

    async def test_emojify_text_does_not_also_run_the_image_effect(self):
        from types import SimpleNamespace
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none())
        image_cog = SimpleNamespace(effect=AsyncMock())
        bot.get_cog = lambda name: image_cog
        cog = ImageExtras(bot)
        ctx = SimpleNamespace(message=SimpleNamespace(attachments=[], reference=None), send=AsyncMock())
        await bot.get_command('emojify').callback(ctx, image='Hi')
        self.assertIn(':regional_indicator_h:', str(ctx.send.await_args.kwargs['view'].to_components()))
        ctx.send.assert_awaited_once()
        image_cog.effect.assert_not_awaited()
        await cog.cog_unload()
        await bot.close()
