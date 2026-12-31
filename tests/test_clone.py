import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.clone import Clone, ClonePanel, media_filename, media_naming, media_urls
from utils import db


class Role:
    type = discord.Role
    def __init__(self, ident, name, permissions=0, managed=False):
        self.id, self.name, self.position, self.managed = ident, name, ident, managed
        self.permissions = discord.Permissions(permissions)
        self.colour = discord.Colour.default()
        self.hoist = self.mentionable = False


class Channel:
    def __init__(self, ident, name, kind, category_id=None, overwrites=None):
        self.id, self.name, self.type, self.category_id, self.position = ident, name, kind, category_id, ident
        self.overwrites = overwrites or {}
        self.topic, self.nsfw, self.slowmode_delay = None, False, 0


def guild(ident, roles, channels):
    return SimpleNamespace(id=ident, default_role=roles[0], fetch_roles=AsyncMock(return_value=roles),
        fetch_channels=AsyncMock(return_value=channels), get_member=lambda _: None, bitrate_limit=96000,
        create_role=AsyncMock(), create_category=AsyncMock(), create_text_channel=AsyncMock(), create_voice_channel=AsyncMock())


class CloneTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_routes_all_actions_to_existing_commands(self):
        bot = SimpleNamespace(is_owner=AsyncMock(return_value=True))
        cog = Clone(bot)
        author = SimpleNamespace(id=5)
        ctx = SimpleNamespace(author=author, guild=SimpleNamespace(id=1, name='Server', icon=None))
        session = ClonePanel(ctx, cog)
        session.run = AsyncMock()
        scenarios = {
            'server': ['1', '2', 'noroles'], 'category': ['1', '2', '3'],
            'media': ['1', '2', 'name prefix 2 1 keep'], 'paid': ['1', '2', '3', '4', ''],
            'stop': ['1'], 'hide': ['1', '20'], 'unhide': ['1'], 'webhooks': ['1', '2'],
        }
        for action, values in scenarios.items():
            with self.subTest(action=action):
                view = await session.view()
                select = next(item for item in view.walk_children() if isinstance(item, discord.ui.Select))
                select._values = [action]
                response = SimpleNamespace(send_modal=AsyncMock(), send_message=AsyncMock())
                interaction = SimpleNamespace(user=author, guild_id=1, response=response)
                await select.callback(interaction)
                modal = response.send_modal.await_args.args[0]
                await modal._cb(interaction, values)
        self.assertEqual(session.run.await_count, len(scenarios))

    async def test_copies_webhook_metadata_with_new_credentials_and_skips_followers(self):
        def hook(name, kind=1, avatar=None):
            return discord.Webhook.from_state({'id': '100', 'type': kind, 'name': name, 'avatar': avatar,
                                               'token': 'private-source-token'}, SimpleNamespace(http=SimpleNamespace(
                token=None, _HTTPClient__session=None, proxy_auth=None, proxy=None)))

        source = SimpleNamespace(webhooks=AsyncMock(return_value=[
            hook('Journal', avatar='abc'), hook('Existing'), hook('Follower', 2), hook('Application', 3), hook('Journal'),
        ]))
        target = SimpleNamespace(webhooks=AsyncMock(return_value=[hook('Existing')]), create_webhook=AsyncMock())
        with patch.object(discord.Asset, 'read', AsyncMock(return_value=b'avatar')):
            result = await Clone(None).copy_webhooks(source, target)
        self.assertEqual(result, (1, 4, 0))
        target.create_webhook.assert_awaited_once_with(name='Journal', avatar=b'avatar', reason='Webhook configuration clone')

    async def test_copies_category_into_existing_target_category(self):
        source_category = Channel(30, 'Source', discord.ChannelType.category)
        source_text = Channel(31, 'help', discord.ChannelType.text, 30)
        target_category = Channel(40, 'Destination', discord.ChannelType.category)
        source = guild(1, [Role(1, '@everyone')], [source_category, source_text])
        target = guild(10, [Role(10, '@everyone')], [target_category])
        target.create_text_channel.return_value = Channel(41, 'help', discord.ChannelType.text, 40)
        counts, problems, _ = await Clone(None).copy_structure(source, target, 30, target_category_id=40)
        self.assertEqual((counts, problems), ([0, 0, 1], []))
        target.create_category.assert_not_awaited()
        self.assertIs(target.create_text_channel.await_args.kwargs['category'], target_category)

    def test_media_rename_modes_and_extension(self):
        self.assertEqual(media_filename(media_naming('name', 'suffix', 3, 7, 'keep'), 1, '.mov'), '008_name.mov')
        self.assertEqual(media_filename(media_naming('name', 'replace', 2, 1, 'mp4'), 0, '.mov'), 'name.mp4')
        self.assertEqual(media_filename(media_naming('name', 'numbered', 2, 1, 'keep'), 2, '.webm'), '03.webm')
        with self.assertRaises(ValueError):
            media_naming('name', 'prefix', 100, 1, 'keep')

    async def test_reuses_compatible_role_and_clones_channels(self):
        source_default, source_role = Role(1, '@everyone'), Role(2, 'Members', 1024)
        target_default, target_role = Role(10, '@everyone'), Role(20, 'Members', 1024)
        category = Channel(30, 'Support', discord.ChannelType.category, overwrites={source_default: discord.PermissionOverwrite(view_channel=False)})
        text = Channel(31, 'help', discord.ChannelType.text, 30, {source_role: discord.PermissionOverwrite(view_channel=True)})
        source, target = guild(1, [source_default, source_role], [category, text]), guild(10, [target_default, target_role], [])
        target_category = Channel(40, 'Support', discord.ChannelType.category)
        target.create_category.return_value = target_category
        target.create_text_channel.return_value = Channel(41, 'help', discord.ChannelType.text, 40)
        counts, issues, mapped = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 1, 1])
        self.assertFalse(issues)
        self.assertEqual(mapped, [(text, target.create_text_channel.return_value)])
        target.create_role.assert_not_awaited()
        self.assertIn(target_default, target.create_category.await_args.kwargs['overwrites'])
        self.assertIn(target_role, target.create_text_channel.await_args.kwargs['overwrites'])
        self.assertIs(target_category, target.create_text_channel.await_args.kwargs['category'])

    async def test_unmapped_overwrite_never_falls_back_to_everyone(self):
        source_default, private = Role(1, '@everyone'), Role(2, 'Private', 1024, managed=True)
        target_default = Role(10, '@everyone')
        source = guild(1, [source_default, private], [Channel(31, 'private', discord.ChannelType.text, overwrites={private: discord.PermissionOverwrite(view_channel=False)})])
        target = guild(10, [target_default], [])
        counts, issues, mapped = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 0])
        self.assertTrue(issues)
        target.create_text_channel.assert_not_awaited()

    async def test_ambiguous_roles_are_not_used(self):
        source_default, source_role = Role(1, '@everyone'), Role(2, 'Private', 1024)
        target_roles = [Role(10, '@everyone'), Role(20, 'Private', 1024), Role(21, 'Private', 1024)]
        source = guild(1, [source_default, source_role], [Channel(31, 'private', discord.ChannelType.text, overwrites={source_role: discord.PermissionOverwrite(view_channel=False)})])
        target = guild(10, target_roles, [])
        counts, issues, mapped = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 0])
        self.assertEqual(len(issues), 2)
        target.create_text_channel.assert_not_awaited()
        self.assertTrue(Clone.clone.checks and Clone.clone_server.checks and Clone.clone_category.checks)

    async def test_clone_options_preserve_safe_mapping_and_allow_explicit_duplicates(self):
        source_default, source_role = Role(1, '@everyone'), Role(2, 'Private', 1024)
        target_default = Role(10, '@everyone')
        source_channel = Channel(31, 'private', discord.ChannelType.text, overwrites={source_role: discord.PermissionOverwrite(view_channel=False)})
        source = guild(1, [source_default, source_role], [source_channel])
        existing = Channel(40, 'private', discord.ChannelType.text)
        target = guild(10, [target_default], [existing])
        counts, issues, _ = await Clone(None).copy_structure(source, target, options={'noroles', 'duplicates'})
        self.assertEqual(counts, [0, 0, 0])
        self.assertTrue(issues)
        target.create_text_channel.assert_not_awaited()
        target.create_text_channel.return_value = Channel(41, 'private', discord.ChannelType.text)
        counts, _, _ = await Clone(None).copy_structure(source, target, options={'noroles', 'duplicates', 'nopermissions'})
        self.assertEqual(counts, [0, 0, 1])
        self.assertEqual(target.create_text_channel.await_args.kwargs['overwrites'], {})

    async def test_media_copy_rechecks_access_and_deduplicates(self):
        attachment = SimpleNamespace(url='https://cdn.discordapp.com/a/test.png', filename='test.png', size=20)
        large = SimpleNamespace(url='https://cdn.discordapp.com/a/video.mp4', filename='video.mp4', size=999999)
        message = SimpleNamespace(attachments=[attachment, large], embeds=[], content=attachment.url)
        self.assertEqual(len(media_urls(message)), 2)
        async def history(**kwargs):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'image')):
            result = await cog.copy_media(source, target, 1, 'prefix', asyncio.Event())
        self.assertEqual(result, (1, 1, 0, False))
        self.assertEqual(target.send.await_count, 2)
        self.assertEqual(target.send.await_args_list[0].kwargs['file'].filename, 'prefix01.png')

    async def test_media_copy_does_not_send_after_access_is_lost(self):
        message = SimpleNamespace(attachments=[SimpleNamespace(url='https://cdn.discordapp.com/a/a.png', filename='a.png', size=1)], embeds=[], content='')
        async def history(**kwargs):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(side_effect=[True, True, False])
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'image')):
            result = await cog.copy_media(source, target, 1, 'x', asyncio.Event())
        self.assertEqual(result, (0, 0, 0, True))
        target.send.assert_not_awaited()

    async def test_category_media_copies_video_only(self):
        message = SimpleNamespace(attachments=[
            SimpleNamespace(url='https://cdn.discordapp.com/a/a.png', filename='a.png', size=1),
            SimpleNamespace(url='https://cdn.discordapp.com/a/a.mp4', filename='a.mp4', size=1)], embeds=[], content='')
        async def history(**kwargs):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'video')):
            result = await cog.copy_media(source, target, 1, 'x', asyncio.Event(), video_only=True)
        self.assertEqual(result, (1, 0, 0, False))
        self.assertEqual(target.send.await_args.kwargs['file'].filename, 'x01.mp4')

    async def test_paid_video_distribution_alternates_pairs(self):
        files = [SimpleNamespace(url=f'https://cdn.discordapp.com/a/{n}.mp4', filename=f'{n}.mp4', size=1) for n in range(5)]
        async def history(**kwargs):
            yield SimpleNamespace(attachments=files, embeds=[], content='')
        channel = SimpleNamespace(type=discord.ChannelType.text, history=history)
        source = SimpleNamespace(fetch_channels=AsyncMock(return_value=[channel]))
        destination1 = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        destination2 = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'video')):
            result = await cog.distribute_videos(source, (destination1, destination2), 1, asyncio.Event())
        self.assertEqual(result, (5, 0, 0, False))
        self.assertEqual([call.kwargs['file'].filename for call in destination1.send.await_args_list],
                         ['liability01.mp4', 'liability02.mp4', 'liability05.mp4'])
        self.assertEqual([call.kwargs['file'].filename for call in destination2.send.await_args_list],
                         ['liability03.mp4', 'liability04.mp4'])


class CloneHideTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.state = None
        actor = SimpleNamespace(id=5, guild_permissions=SimpleNamespace(manage_channels=True))
        self.actor = actor
        self.channel = SimpleNamespace(id=20, name='room', permissions_for=lambda _: SimpleNamespace(manage_channels=True),
            overwrites_for=lambda _: discord.PermissionOverwrite(view_channel=self.state, send_messages=False), set_permissions=AsyncMock())
        self.guild = SimpleNamespace(id=10, me=actor, default_role=object(), text_channels=[self.channel],
            fetch_member=AsyncMock(return_value=actor), fetch_channel=AsyncMock(return_value=self.channel))
        self.bot = SimpleNamespace(get_guild=lambda _: self.guild, is_owner=AsyncMock(return_value=True))
        self.cog = Clone(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(author=actor, send=AsyncMock())
        self.interaction = SimpleNamespace(user=actor, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                           message=SimpleNamespace(edit=AsyncMock()))

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_uncertain_hide_can_restore_original_visibility(self):
        async def uncertain(*args, **kwargs):
            self.state = False
            raise asyncio.TimeoutError()
        self.channel.set_permissions.side_effect = uncertain
        with patch('cogs.clone.send_confirm', AsyncMock()) as confirm:
            await Clone.hide.callback(self.cog, self.ctx, 10, 1)
            await confirm.await_args.args[3](self.interaction)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM clone_hidden_channels WHERE channel_id=?', 20))
        self.channel.set_permissions.side_effect = None
        with patch('cogs.clone.send_confirm', AsyncMock()) as confirm:
            await Clone.unhide.callback(self.cog, self.ctx, 10)
            await confirm.await_args.args[3](self.interaction)
        overwrite = self.channel.set_permissions.await_args.kwargs['overwrite']
        self.assertIsNone(overwrite.view_channel)
        self.assertFalse(overwrite.send_messages)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM clone_hidden_channels WHERE channel_id=?', 20))


if __name__ == '__main__':
    unittest.main()
