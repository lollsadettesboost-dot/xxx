import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import discord
from PIL import Image
from unittest.mock import AsyncMock, patch

from cogs.owner import EmojiRenameError, EmojiTools
from utils import emojis as E


class FakeEmoji:
    def __init__(self, name, emoji_id, animated=False):
        self.name, self.id, self.animated = name, emoji_id, animated
        self.edit = AsyncMock(side_effect=self._edit)
        self.delete = AsyncMock()

    async def _edit(self, *, name):
        self.name = name
        return self

    def __str__(self):
        return f"<{'a' if self.animated else ''}:{self.name}:{self.id}>"


class EmojiRenameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(self.restore_cwd)
        self.bot = type('Bot', (), {})()
        self.bot.create_application_emoji = AsyncMock()
        self.tools = EmojiTools(self.bot)
        self.reload_patch = patch('cogs.owner.E.reload')
        self.reload_patch.start()
        self.addCleanup(self.reload_patch.stop)

    def restore_cwd(self):
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    async def test_startup_renames_all_and_updates_saved_ids_without_upload(self):
        first = FakeEmoji('hedwig_tick', 123)
        animated = FakeEmoji('HedwigDance', 456, animated=True)
        other = FakeEmoji('other', 789)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, animated, other])
        self.tools._save({'tick': str(first), 'loading': str(animated), 'other': str(other)})
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'false'}):
            await self.tools.on_ready()
            await self.tools.on_ready()
        self.assertEqual(self.tools._load(), {'tick': '<:liability_tick:123>',
                                               'loading': '<a:liabilityDance:456>',
                                               'other': '<:other:789>'})
        first.edit.assert_awaited_once_with(name='liability_tick')
        animated.edit.assert_awaited_once_with(name='liabilityDance')
        other.edit.assert_not_awaited()
        first.delete.assert_not_awaited()
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_sync_uses_renamed_existing_emoji_and_keeps_saved_references(self):
        first = FakeEmoji('hedwig_tick', 123)
        another = FakeEmoji('hedwig_unrelated', 456)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, another])
        self.tools._save({'tick': str(first), 'custom': str(another)})
        os.mkdir('emoji_images')
        with open('emoji_images/tick.png', 'wb') as image:
            image.write(b'image')
        self.assertEqual(await self.tools.sync_folder(), (0, []))
        self.assertEqual(self.tools._load(), {'tick': '<:liability_tick:123>',
                                               'custom': '<:liability_unrelated:456>'})
        self.bot.create_application_emoji.assert_not_awaited()
        first.delete.assert_not_awaited()

    async def test_too_long_name_blocks_upload_and_preserves_successes(self):
        first = FakeEmoji('hedwig_tick', 123)
        long_name = FakeEmoji('hedwig_' + 'x' * 25, 456)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, long_name])
        self.tools._save({'tick': str(first), 'custom': str(long_name)})
        with self.assertRaises(EmojiRenameError):
            await self.tools._existing()
        self.assertEqual(self.tools._load()['tick'], '<:liability_tick:123>')
        self.assertEqual(self.tools._load()['custom'], str(long_name))
        long_name.edit.assert_not_awaited()
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_sync_stops_if_discord_rejects_rename(self):
        emoji = FakeEmoji('hedwig_tick', 123)
        response = SimpleNamespace(status=400, reason='Bad Request')
        emoji.edit.side_effect = discord.HTTPException(response, 'rename rejected')
        self.bot.fetch_application_emojis = AsyncMock(return_value=[emoji])
        os.mkdir('emoji_images')
        with open('emoji_images/tick.png', 'wb') as image:
            image.write(b'image')
        done, failed = await self.tools.sync_folder()
        self.assertEqual(done, 0)
        self.assertIn('rename rejected', failed[0])
        self.bot.create_application_emoji.assert_not_awaited()
        emoji.delete.assert_not_awaited()

    async def test_startup_recovers_missing_file_without_uploading(self):
        self.reload_patch.stop()
        original_tick, original_loading = E.TICK, E.LOADING
        self.addCleanup(setattr, E, 'TICK', original_tick)
        self.addCleanup(setattr, E, 'LOADING', original_loading)
        first = FakeEmoji('hedwig_tick', 123)
        animated = FakeEmoji('liability_loading', 456, animated=True)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, animated])
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'false'}):
            await self.tools.on_ready()
        self.assertEqual(self.tools._load(), {'tick': '<:liability_tick:123>',
                                               'loading': '<a:liability_loading:456>'})
        self.assertEqual(E.TICK, '<:liability_tick:123>')
        self.assertEqual(E.LOADING, '<a:liability_loading:456>')
        self.bot.create_application_emoji.assert_not_awaited()
        first.delete.assert_not_awaited()
        animated.delete.assert_not_awaited()

    async def test_recovers_partial_map_without_overwriting_saved_slot(self):
        first = FakeEmoji('liability_tick', 123)
        saved = FakeEmoji('other_custom', 456)
        loading = FakeEmoji('liability_loading', 789, animated=True)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, saved, loading])
        self.tools._save({'tick': str(saved)})
        await self.tools.on_ready()
        self.assertEqual(self.tools._load(), {'tick': str(saved), 'loading': str(loading)})
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_rename_failure_still_restores_existing_reference(self):
        emoji = FakeEmoji('hedwig_tick', 123)
        emoji.edit.side_effect = discord.HTTPException(SimpleNamespace(status=400, reason='Bad Request'), 'rejected')
        self.bot.fetch_application_emojis = AsyncMock(return_value=[emoji])
        await self.tools.on_ready()
        self.assertEqual(self.tools._load(), {'tick': '<:hedwig_tick:123>'})
        self.bot.create_application_emoji.assert_not_awaited()
        emoji.delete.assert_not_awaited()

    async def test_ambiguous_names_do_not_get_selected_or_uploaded(self):
        first = FakeEmoji('liability_tick', 123)
        second = FakeEmoji('liability_tick', 456)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, second])
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'true'}):
            await self.tools.on_ready()
        self.assertFalse(os.path.exists('data/emojis.json'))
        self.bot.create_application_emoji.assert_not_awaited()
        first.delete.assert_not_awaited()
        second.delete.assert_not_awaited()

    async def test_invalid_saved_map_is_preserved(self):
        os.mkdir('data')
        with open('data/emojis.json', 'w') as file:
            file.write('{broken')
        self.bot.fetch_application_emojis = AsyncMock(return_value=[FakeEmoji('hedwig_tick', 123)])
        await self.tools.on_ready()
        with open('data/emojis.json') as file:
            self.assertEqual(file.read(), '{broken')
        self.bot.fetch_application_emojis.assert_not_awaited()
        self.bot.create_application_emoji.assert_not_awaited()

    @staticmethod
    def image_bytes(color):
        image = Image.new('RGBA', (128, 128), color)
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        return buffer.getvalue()

    async def test_help_image_matches_after_resizing(self):
        source = (Path(__file__).resolve().parent.parent / 'emoji_images/help.png').read_bytes()
        with Image.open(io.BytesIO(source)) as image:
            image = image.convert('RGBA').resize((128, 128), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        self.assertTrue(self.tools._same_image(source, buffer.getvalue()))

    async def test_help_image_is_replaced_once_and_reference_updated(self):
        os.mkdir('emoji_images')
        requested = self.image_bytes('blue')
        with open('emoji_images/help.png', 'wb') as file:
            file.write(requested)
        old = FakeEmoji('liability_help', 123)
        old.read = AsyncMock(return_value=self.image_bytes('red'))
        new = FakeEmoji('temporary', 456)
        self.bot.create_application_emoji = AsyncMock(return_value=new)
        self.tools._save({'help': str(old), 'tick': '<:liability_tick:999>'})
        await self.tools._refresh_help({'liability_help': old})
        self.assertEqual(self.tools._load(), {'help': '<:liability_help:456>',
                                               'tick': '<:liability_tick:999>'})
        old.delete.assert_awaited_once()
        new.edit.assert_awaited_once_with(name='liability_help')
        self.bot.create_application_emoji.assert_awaited_once()
        await self.tools._refresh_help({'liability_help': new})
        self.bot.create_application_emoji.assert_awaited_once()

    async def test_first_start_uploads_help_only_once(self):
        os.mkdir('emoji_images')
        with open('emoji_images/help.png', 'wb') as file:
            file.write(self.image_bytes('blue'))
        live = []
        async def create(*, name, image):
            new = FakeEmoji(name, 456)
            live.append(new)
            return new
        self.bot.fetch_application_emojis = AsyncMock(side_effect=lambda: list(live))
        self.bot.create_application_emoji = AsyncMock(side_effect=create)
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'true'}):
            await self.tools.on_ready()
        self.assertEqual(self.tools._load()['help'], '<:liability_help:456>')
        self.bot.create_application_emoji.assert_awaited_once()

    async def test_help_image_upload_failure_keeps_old_emoji(self):
        os.mkdir('emoji_images')
        with open('emoji_images/help.png', 'wb') as file:
            file.write(self.image_bytes('blue'))
        old = FakeEmoji('liability_help', 123)
        old.read = AsyncMock(return_value=self.image_bytes('red'))
        self.tools._save({'help': str(old)})
        self.bot.create_application_emoji.side_effect = discord.HTTPException(
            SimpleNamespace(status=400, reason='Bad Request'), 'upload rejected')
        with self.assertRaises(discord.HTTPException):
            await self.tools._refresh_help({'liability_help': old})
        old.delete.assert_not_awaited()
        self.assertEqual(self.tools._load()['help'], str(old))

    async def test_matching_existing_image_is_reused_without_state_file(self):
        os.mkdir('emoji_images')
        requested = self.image_bytes('blue')
        with open('emoji_images/help.png', 'wb') as file:
            file.write(requested)
        old = FakeEmoji('liability_help', 123)
        old.read = AsyncMock(return_value=requested)
        await self.tools._refresh_help({'liability_help': old})
        self.assertEqual(self.tools._load()['help'], str(old))
        old.delete.assert_not_awaited()
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_later_manual_help_update_is_preserved_on_restart(self):
        os.mkdir('emoji_images')
        with open('emoji_images/help.png', 'wb') as file:
            file.write(self.image_bytes('blue'))
        old = FakeEmoji('liability_help', 123)
        new = FakeEmoji('liability_help', 456)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[old])
        self.bot.create_application_emoji = AsyncMock(return_value=new)
        attachment = SimpleNamespace(read=AsyncMock(return_value=self.image_bytes('green')))
        ctx = SimpleNamespace(message=SimpleNamespace(attachments=[attachment]), send=AsyncMock())
        await EmojiTools.emojis_add.callback(self.tools, ctx, 'help')
        await self.tools._refresh_help({'liability_help': new})
        self.assertEqual(self.tools._load()['help'], '<:liability_help:456>')
        self.bot.create_application_emoji.assert_awaited_once()
        new.delete.assert_not_awaited()

    async def test_failed_help_rename_can_resume_with_temporary_emoji(self):
        os.mkdir('emoji_images')
        requested = self.image_bytes('blue')
        with open('emoji_images/help.png', 'wb') as file:
            file.write(requested)
        old = FakeEmoji('liability_help', 123)
        old.read = AsyncMock(return_value=self.image_bytes('red'))
        new = FakeEmoji('temporary', 456)
        new.read = AsyncMock(return_value=requested)
        new.edit.side_effect = discord.HTTPException(SimpleNamespace(status=400, reason='Bad Request'), 'rename rejected')
        self.bot.create_application_emoji = AsyncMock(return_value=new)
        with self.assertRaises(discord.HTTPException):
            await self.tools._refresh_help({'liability_help': old})
        self.assertEqual(self.tools._load()['help'], '<:temporary:456>')
        name = self.bot.create_application_emoji.await_args.kwargs['name']
        new.edit.side_effect = new._edit
        await self.tools._refresh_help({name: new})
        self.assertEqual(self.tools._load()['help'], '<:liability_help:456>')
        self.bot.create_application_emoji.assert_awaited_once()

    async def test_repairs_saved_reference_after_interrupted_rename(self):
        emoji = FakeEmoji('liability_tick', 123)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[emoji])
        self.tools._save({'tick': '<:hedwig_tick:123>'})
        await self.tools._existing()
        self.assertEqual(self.tools._load()['tick'], '<:liability_tick:123>')
        emoji.edit.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
