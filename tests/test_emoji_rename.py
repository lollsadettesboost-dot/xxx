import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import discord
from PIL import Image
from unittest.mock import AsyncMock, patch

from cogs.owner import EmojiTools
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

    async def test_startup_reconciles_saved_ids_without_upload(self):
        first = FakeEmoji('liability_tick', 123)
        animated = FakeEmoji('liabilityDance', 456, animated=True)
        other = FakeEmoji('other', 789)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, animated, other])
        self.tools._save({'tick': '<:previous_tick:123>', 'loading': '<a:previousDance:456>', 'other': str(other)})
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'false'}):
            await self.tools.on_ready()
            await self.tools.on_ready()
        self.assertEqual(self.tools._load(), {'tick': '<:liability_tick:123>',
                                               'loading': '<a:liabilityDance:456>',
                                               'other': '<:other:789>'})
        first.edit.assert_not_awaited()
        animated.edit.assert_not_awaited()
        other.edit.assert_not_awaited()
        first.delete.assert_not_awaited()
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_sync_uses_existing_emoji_and_keeps_saved_references(self):
        first = FakeEmoji('liability_tick', 123)
        another = FakeEmoji('liability_unrelated', 456)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, another])
        self.tools._save({'tick': '<:previous_tick:123>', 'custom': '<:previous_unrelated:456>'})
        os.mkdir('emoji_images')
        with open('emoji_images/tick.png', 'wb') as image:
            image.write(b'image')
        self.assertEqual(await self.tools.sync_folder(), (0, []))
        self.assertEqual(self.tools._load(), {'tick': '<:liability_tick:123>',
                                               'custom': '<:liability_unrelated:456>'})
        self.bot.create_application_emoji.assert_not_awaited()
        first.delete.assert_not_awaited()

    async def test_existing_does_not_change_unrelated_emoji(self):
        emoji = FakeEmoji('unrelated', 123)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[emoji])
        self.tools._save({'custom': str(emoji)})
        await self.tools._existing()
        self.assertEqual(self.tools._load()['custom'], str(emoji))
        emoji.edit.assert_not_awaited()
        emoji.delete.assert_not_awaited()

    async def test_sync_stops_if_discord_fetch_fails(self):
        response = SimpleNamespace(status=400, reason='Bad Request')
        self.bot.fetch_application_emojis = AsyncMock(side_effect=discord.HTTPException(response, 'fetch rejected'))
        os.mkdir('emoji_images')
        with open('emoji_images/tick.png', 'wb') as image:
            image.write(b'image')
        done, failed = await self.tools.sync_folder()
        self.assertEqual(done, 0)
        self.assertIn('fetch rejected', failed[0])
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_explicit_prefix_rename_preserves_ids_and_avoids_collisions(self):
        first = FakeEmoji('former_tick', 123)
        collision = FakeEmoji('former_help', 456)
        occupied = FakeEmoji('liability_help', 789)
        unrelated = FakeEmoji('other', 999)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[first, collision, occupied, unrelated])
        self.tools._save({'tick': str(first), 'help': str(collision)})
        ctx = SimpleNamespace(send=AsyncMock())
        await EmojiTools.emojis_renameprefix.callback(self.tools, ctx, 'former')
        first.edit.assert_awaited_once_with(name='liability_tick')
        collision.edit.assert_not_awaited()
        unrelated.edit.assert_not_awaited()
        first.delete.assert_not_awaited()
        collision.delete.assert_not_awaited()
        self.assertEqual(self.tools._load()['tick'], '<:liability_tick:123>')
        self.assertEqual(self.tools._load()['help'], '<:former_help:456>')
        ctx.send.assert_awaited_once()

    async def test_startup_recovers_missing_file_without_uploading(self):
        self.reload_patch.stop()
        original_tick, original_loading = E.TICK, E.LOADING
        self.addCleanup(setattr, E, 'TICK', original_tick)
        self.addCleanup(setattr, E, 'LOADING', original_loading)
        first = FakeEmoji('liability_tick', 123)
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

    async def test_saved_unrelated_custom_emoji_is_preserved(self):
        emoji = FakeEmoji('custom_tick', 123)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[emoji])
        self.tools._save({'tick': str(emoji)})
        await self.tools.on_ready()
        self.assertEqual(self.tools._load(), {'tick': str(emoji)})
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
        self.bot.fetch_application_emojis = AsyncMock(return_value=[FakeEmoji('unrelated_tick', 123)])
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
        self.tools._save({'tick': '<:previous_tick:123>'})
        await self.tools._existing()
        self.assertEqual(self.tools._load()['tick'], '<:liability_tick:123>')
        emoji.edit.assert_not_awaited()

    async def test_interface_sync_adds_missing_slots_and_keeps_existing_custom_emoji(self):
        os.mkdir('emoji_images')
        for slot in ('ui_modules', 'ui_help', 'ui_home', 'ui_security'):
            Path(f'emoji_images/{slot}.png').write_bytes(self.image_bytes('white'))
        tick = FakeEmoji('liability_tick', 123)
        manual = FakeEmoji('my_help', 234)
        home = FakeEmoji('liability_ui_home', 345)
        collision = [FakeEmoji('liability_ui_security', 456), FakeEmoji('liability_ui_security', 567)]
        live = [tick, manual, home, *collision]
        self.tools._save({'tick': str(tick), 'ui_help': str(manual)})
        self.bot.fetch_application_emojis = AsyncMock(side_effect=lambda: list(live))

        async def create(*, name, image):
            self.assertEqual(image, self.image_bytes('white'))
            emoji = FakeEmoji(name, 678)
            live.append(emoji)
            return emoji

        self.bot.create_application_emoji = AsyncMock(side_effect=create)
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'true'}):
            await self.tools.on_ready()
            await self.tools.on_ready()
        self.assertEqual(self.bot.create_application_emoji.await_count, 1)
        self.assertEqual(self.bot.create_application_emoji.await_args.kwargs['name'], 'liability_ui_modules')
        saved = self.tools._load()
        self.assertEqual(saved['tick'], str(tick))
        self.assertEqual(saved['ui_help'], str(manual))
        self.assertEqual(saved['ui_home'], str(home))
        self.assertEqual(saved['ui_modules'], '<:liability_ui_modules:678>')
        self.assertNotIn('ui_security', saved)
        for emoji in live:
            emoji.delete.assert_not_awaited()

    async def test_startup_uploads_all_packaged_interface_images_once(self):
        os.mkdir('emoji_images')
        assets = Path(__file__).resolve().parent.parent / 'emoji_images'
        for slot in E.UI_SLOTS:
            shutil.copyfile(assets / f'{slot}.png', Path('emoji_images') / f'{slot}.png')
        self.tools._save({'tick': '<:custom_tick:123>'})
        live = []
        self.bot.fetch_application_emojis = AsyncMock(side_effect=lambda: list(live))

        async def create(*, name, image):
            slot = name.removeprefix('liability_')
            self.assertEqual(image, (assets / f'{slot}.png').read_bytes())
            emoji = FakeEmoji(name, 100000000000000000 + len(live))
            live.append(emoji)
            return emoji

        self.bot.create_application_emoji = AsyncMock(side_effect=create)
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'true'}):
            await self.tools.on_ready()
            await self.tools.on_ready()
        self.assertTrue({'ui_help', 'ui_previous', 'ui_next', 'ui_expand', 'ui_collapse',
                         'ui_return', 'ui_close', 'ui_banner', 'ui_user', 'ui_avatar'} <= set(E.UI_SLOTS))
        self.assertEqual(self.bot.create_application_emoji.await_count, len(E.UI_SLOTS))
        self.assertEqual(set(self.tools._load()), set(E.UI_SLOTS) | {'tick'})
        self.assertTrue(all(len(emoji.name) <= 32 for emoji in live))
        for emoji in live:
            emoji.delete.assert_not_awaited()

    async def test_interface_sync_respects_disabled_auto_sync(self):
        os.mkdir('emoji_images')
        Path('emoji_images/ui_home.png').write_bytes(self.image_bytes('white'))
        self.tools._save({'tick': '<:liability_tick:123>'})
        self.bot.fetch_application_emojis = AsyncMock(return_value=[])
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'false'}):
            await self.tools.on_ready()
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_failed_interface_upload_is_not_retried_during_reconnect(self):
        os.mkdir('emoji_images')
        Path('emoji_images/ui_warning.png').write_bytes(self.image_bytes('yellow'))
        self.bot.fetch_application_emojis = AsyncMock(return_value=[])
        self.bot.create_application_emoji.side_effect = discord.HTTPException(
            SimpleNamespace(status=400, reason='Bad Request'), 'upload rejected')
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'true'}):
            await self.tools.on_ready()
            await self.tools.on_ready()
        self.bot.create_application_emoji.assert_awaited_once()
        self.assertNotIn('ui_warning', self.tools._load())

    async def test_regular_sync_preserves_manual_interface_override(self):
        os.mkdir('emoji_images')
        Path('emoji_images/ui_help.png').write_bytes(self.image_bytes('white'))
        existing = FakeEmoji('liability_ui_help', 321)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[existing])
        self.tools._save({'ui_help': '<:my_help:123>'})
        self.assertEqual(await self.tools.sync_folder(), (0, []))
        self.assertEqual(self.tools._load()['ui_help'], '<:my_help:123>')
        existing.delete.assert_not_awaited()
        self.bot.create_application_emoji.assert_not_awaited()

    async def test_packaged_white_icons_and_distinct_progress_pieces(self):
        assets = Path(__file__).resolve().parent.parent / 'emoji_images'
        import json
        slots = json.loads((assets / 'white-slots.json').read_text())
        self.assertEqual(len(slots), len(set(slots)))
        for slot in slots:
            self.assertIn(slot, E.all_slots())
            self.assertLessEqual(len(self.tools._white_name(slot)), 32)
            with Image.open(assets / f'{slot}.png') as im:
                for r, g, b, alpha in im.convert('RGBA').getdata():
                    if alpha:
                        self.assertEqual((r, g), (g, b), slot)
        for suffix in ('mid', 'right'):
            with Image.open(assets / f'bar_{suffix}_empty.png') as empty:
                self.assertIn(0, empty.getchannel('A').getdata())
                self.assertGreater(empty.getchannel('A').getextrema()[1], 0)

    async def test_white_sync_reuses_or_uploads_without_deleting_existing(self):
        os.mkdir('emoji_images')
        Path('emoji_images/white-slots.json').write_text('["ui_vm_lock", "ui_vm_hide"]')
        for slot in ('ui_vm_lock', 'ui_vm_hide'):
            Path(f'emoji_images/{slot}.png').write_bytes(self.image_bytes('white'))
        old = FakeEmoji('liability_ui_vm_lock', 123)
        white = FakeEmoji('liability_w_ui_vm_hide', 456)
        self.tools._save({'ui_vm_lock': str(old)})
        live = [old, white]
        self.bot.fetch_application_emojis = AsyncMock(side_effect=lambda: list(live))

        async def create(*, name, image):
            emoji = FakeEmoji(name, 789)
            live.append(emoji)
            return emoji

        self.bot.create_application_emoji.side_effect = create
        self.assertEqual(await self.tools.sync_white_slots(), (1, []))
        self.assertEqual(self.tools._load(), {'ui_vm_lock': '<:liability_w_ui_vm_lock:789>',
                                               'ui_vm_hide': str(white)})
        self.assertEqual(await self.tools.sync_white_slots(), (0, []))
        self.bot.create_application_emoji.assert_awaited_once()
        old.delete.assert_not_awaited()
        white.delete.assert_not_awaited()

    async def test_first_start_does_not_upload_recolored_non_ui_twice(self):
        os.mkdir('emoji_images')
        Path('emoji_images/white-slots.json').write_text('["tick"]')
        Path('emoji_images/tick.png').write_bytes(self.image_bytes('white'))
        live = []
        self.bot.fetch_application_emojis = AsyncMock(side_effect=lambda: list(live))

        async def create(*, name, image):
            emoji = FakeEmoji(name, 123)
            live.append(emoji)
            return emoji

        self.bot.create_application_emoji.side_effect = create
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'true'}):
            await self.tools.on_ready()
        self.bot.create_application_emoji.assert_awaited_once()
        self.assertEqual(self.tools._load()['tick'], '<:liability_w_tick:123>')

    async def test_white_sync_failure_keeps_old_reference_and_retries(self):
        os.mkdir('emoji_images')
        Path('emoji_images/white-slots.json').write_text('["ui_vm_lock"]')
        Path('emoji_images/ui_vm_lock.png').write_bytes(self.image_bytes('white'))
        old = FakeEmoji('liability_ui_vm_lock', 123)
        self.tools._save({'ui_vm_lock': str(old)})
        self.bot.fetch_application_emojis = AsyncMock(return_value=[old])
        self.bot.create_application_emoji.side_effect = discord.HTTPException(
            SimpleNamespace(status=400, reason='Bad Request'), 'upload rejected')
        count, errors = await self.tools.sync_white_slots()
        self.assertEqual(count, 0)
        self.assertIn('ui_vm_lock', errors[0])
        self.assertEqual(self.tools._load()['ui_vm_lock'], str(old))
        old.delete.assert_not_awaited()

    async def test_white_sync_recovers_saved_map_from_discord(self):
        os.mkdir('emoji_images')
        Path('emoji_images/white-slots.json').write_text('["ui_vm_lock"]')
        old = FakeEmoji('liability_ui_vm_lock', 123)
        white = FakeEmoji('liability_w_ui_vm_lock', 456)
        self.bot.fetch_application_emojis = AsyncMock(return_value=[old, white])
        await self.tools._existing()
        self.assertEqual(self.tools._load()['ui_vm_lock'], str(white))
        old.delete.assert_not_awaited()

    async def test_ambiguous_white_emoji_does_not_replace_original(self):
        os.mkdir('emoji_images')
        Path('emoji_images/white-slots.json').write_text('["ui_vm_lock"]')
        old = FakeEmoji('liability_ui_vm_lock', 123)
        self.tools._save({'ui_vm_lock': str(old)})
        self.bot.fetch_application_emojis = AsyncMock(return_value=[
            old, FakeEmoji('liability_w_ui_vm_lock', 456), FakeEmoji('liability_w_ui_vm_lock', 789)])
        count, errors = await self.tools.sync_white_slots()
        self.assertEqual(count, 0)
        self.assertIn('ambiguous', errors[0])
        self.assertEqual(self.tools._load()['ui_vm_lock'], str(old))
        old.delete.assert_not_awaited()

    async def test_white_startup_respects_auto_sync_setting(self):
        os.mkdir('emoji_images')
        Path('emoji_images/white-slots.json').write_text('["help", "ui_vm_lock"]')
        Path('emoji_images/help.png').write_bytes(self.image_bytes('white'))
        self.bot.fetch_application_emojis = AsyncMock(return_value=[])
        with patch.dict(os.environ, {'AUTO_SYNC_EMOJIS': 'false'}):
            await self.tools.on_ready()
        self.bot.create_application_emoji.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
