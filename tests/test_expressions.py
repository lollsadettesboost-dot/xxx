import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.expressions import Expressions


class ExpressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_raw_extracts_and_deduplicates_component_emojis(self):
        source = Mock(spec=discord.Message)
        source.content = '<:cat:123456789012345678>'
        source.components = [SimpleNamespace(to_dict=lambda: {'content': '<:cat:123456789012345678> <a:dog:123456789012345679>'})]
        source.embeds = []
        reference = SimpleNamespace(channel_id=2, message_id=3, resolved=source)
        ctx = SimpleNamespace(channel=SimpleNamespace(id=2), message=SimpleNamespace(reference=reference), send=AsyncMock())
        await Expressions.raw.callback(Expressions(None), ctx)
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertEqual(output.count('`<:cat:123456789012345678>`'), 1)
        self.assertIn('<a:dog:123456789012345679>', output)

    async def test_bulk_stickers_are_deduplicated_and_failures_counted(self):
        first = SimpleNamespace(id=1, name='one', read=AsyncMock(return_value=b'image'))
        second = SimpleNamespace(id=2, name='two', read=AsyncMock(side_effect=ValueError('invalid')))
        async def history(**kwargs):
            yield SimpleNamespace(stickers=[first, second])
            yield SimpleNamespace(stickers=[first])
        ctx = SimpleNamespace(channel=SimpleNamespace(history=history), send=AsyncMock())
        cog = Expressions(None)
        cog.upload_sticker = AsyncMock()
        with patch('cogs.expressions.asyncio.sleep', AsyncMock()):
            await Expressions.steals.callback(cog, ctx)
        cog.upload_sticker.assert_awaited_once_with(ctx, b'image', 'one')
        first.read.assert_awaited_once()
        self.assertIn('**1** stickers; **1**', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_emoji_management_only_changes_server_emoji(self):
        emoji = SimpleNamespace(id=123456789012345678, name='before', delete=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(emojis=[emoji], create_custom_emoji=AsyncMock(return_value=':new:')),
                              author='Owner', send=AsyncMock())
        cog = Expressions(None)
        await Expressions.deleteemoji.callback(cog, ctx, 'elsewhere')
        emoji.delete.assert_not_awaited()
        await Expressions.emoji_remove.callback(cog, ctx, '<:before:123456789012345678>')
        emoji.delete.assert_awaited_once()
        with patch('cogs.expressions.fetch_public', AsyncMock(return_value=b'image')) as fetch:
            await Expressions.emoji_add.callback(cog, ctx, 'new', 'https://example.org/a.png')
        fetch.assert_awaited_once()
        ctx.guild.create_custom_emoji.assert_awaited_once()
        self.assertTrue(Expressions.emoji_add.checks and Expressions.emoji_remove.checks)

    async def test_rename_is_in_place_and_checks_permissions(self):
        emoji = SimpleNamespace(id=123456789012345678, name='before', edit=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(emojis=[emoji]), author=SimpleNamespace(name='Owner'), send=AsyncMock())
        cog = Expressions(SimpleNamespace())
        await Expressions.rename_emoji.callback(cog, ctx, '<:before:123456789012345678>', 'after')
        self.assertEqual(emoji.edit.await_args.kwargs['name'], 'after')
        self.assertEqual(emoji.id, 123456789012345678)
        self.assertTrue(Expressions.rename_emoji.checks)
        self.assertTrue(Expressions.rename_sticker.checks)

    async def test_findemoji_adds_from_cdn_and_limits_batch(self):
        images = SimpleNamespace(fetch=AsyncMock(return_value=b'image'))
        bot = SimpleNamespace(get_cog=lambda name: images)
        guild = SimpleNamespace(create_custom_emoji=AsyncMock(return_value=':added:'))
        ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(name='Owner'), send=AsyncMock(),
                              message=SimpleNamespace(reference=None))
        source = ' '.join(f'<:em{i}:12345678901234567{i}>' for i in range(12))
        await Expressions.findemoji.callback(Expressions(bot), ctx, text=source)
        self.assertEqual(guild.create_custom_emoji.await_count, 10)
        self.assertEqual(images.fetch.await_count, 10)
        self.assertTrue(images.fetch.await_args_list[0].args[0].startswith('https://cdn.discordapp.com/emojis/'))

    async def test_sticker_emoji_conversions_upload_the_converted_asset(self):
        import io
        from PIL import Image
        raw = io.BytesIO()
        Image.new('RGBA', (12, 10), (1, 2, 3, 255)).save(raw, format='PNG')
        sticker = SimpleNamespace(name='example', read=AsyncMock(return_value=raw.getvalue()))
        async def create_sticker(**kwargs):
            image = Image.open(kwargs['file'].fp)
            self.assertEqual(image.size, (320, 320))
            return SimpleNamespace(name=kwargs['name'])
        guild = SimpleNamespace(create_sticker=AsyncMock(side_effect=create_sticker),
                                create_custom_emoji=AsyncMock(return_value=':example:'))
        ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(name='Owner'), send=AsyncMock(),
                              message=SimpleNamespace(stickers=[sticker], reference=None, attachments=[]))
        cog = Expressions(SimpleNamespace(get_cog=lambda name: None))
        await Expressions.find_sticker.callback(cog, ctx)
        guild.create_sticker.assert_awaited_once()
        await Expressions.sticker2emoji.callback(cog, ctx, name='converted')
        uploaded = guild.create_custom_emoji.await_args.kwargs['image']
        self.assertEqual(Image.open(io.BytesIO(uploaded)).size, (128, 128))
        self.assertTrue(Expressions.find_sticker.checks and Expressions.sticker2emoji.checks)
