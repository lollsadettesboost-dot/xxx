import base64
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.serverbackup import ServerBackup
from utils import db
from utils.serverbackup import snapshot_server


def role(ident, managed=False):
    return SimpleNamespace(id=ident, name=f'role{ident}', colour=discord.Colour(123), hoist=False,
                           mentionable=False, permissions=discord.Permissions(send_messages=True), position=1, managed=managed)


class ServerSnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_keeps_roles_overwrites_messages_and_bounded_attachments(self):
        everyone, staff = role(1), role(2)
        overwrite = discord.PermissionOverwrite(view_channel=False)
        class Channel:
            id, name, type, category_id, position = 3, 'general', discord.ChannelType.text, None, 0
            topic, nsfw, slowmode_delay = 'topic', False, 0
            overwrites = {discord.Object(2, type=discord.Role): overwrite}
            def permissions_for(self, member):
                return SimpleNamespace(view_channel=True, read_message_history=True)
            async def history(self, limit):
                yield SimpleNamespace(id=9, author=SimpleNamespace(display_name='Author', display_avatar=SimpleNamespace(url='https://example.com/avatar')),
                                      content='Hello', components=[], embeds=[], is_system=lambda: False,
                                      attachments=[SimpleNamespace(size=3, filename='a.png', url='https://example.com/a.png')])
        channel = Channel()
        member = SimpleNamespace(id=7, bot=False, roles=[everyone, staff])
        async def members(limit):
            yield member
        guild = SimpleNamespace(id=1, name='Server', me=object(), members=[member], fetch_roles=AsyncMock(return_value=[everyone, staff]),
                                fetch_channels=AsyncMock(return_value=[channel]), fetch_members=members,
                                active_threads=AsyncMock(return_value=[]),
                                fetch_emojis=AsyncMock(return_value=[]), webhooks=AsyncMock(return_value=[]),
                                icon=None, banner=None, splash=None, verification_level=SimpleNamespace(value=0),
                                default_notifications=SimpleNamespace(value=0), explicit_content_filter=SimpleNamespace(value=0),
                                afk_timeout=300, afk_channel=None, system_channel=None, preferred_locale=SimpleNamespace(value='en-US'))
        with patch('utils.serverbackup.fetch_public', AsyncMock(return_value=b'abc')):
            data = await snapshot_server(guild, 50)
        self.assertEqual(data['member_roles'], {'7': [2]})
        self.assertEqual(data['channels'][0]['overwrites'][0]['id'], 2)
        self.assertTrue(data['channels'][0]['overwrites'][0]['role'])
        self.assertEqual(data['messages']['3'][0]['content'], 'Hello')
        self.assertEqual(base64.b64decode(data['messages']['3'][0]['files'][0]['data']), b'abc')
        self.assertEqual(data['warnings'], [])


class ServerBackupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = ServerBackup(SimpleNamespace(is_owner=AsyncMock(return_value=False)))
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=2), guild=SimpleNamespace(id=1, owner_id=2, name='Server'), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_backup_metadata_is_private_to_creator_or_bot_owner(self):
        await db.execute('INSERT INTO server_backups VALUES (?,?,?,?,?,?)', '12345678', 1, 2, 100, 'Server', '{}')
        self.assertIsNotNone(await self.cog.owned(self.ctx, '12345678'))
        self.ctx.author.id = 3
        self.assertIsNone(await self.cog.owned(self.ctx, '12345678'))
        self.cog.bot.is_owner.return_value = True
        self.assertIsNotNone(await self.cog.owned(self.ctx, '12345678'))

    async def test_create_persists_snapshot_and_reports_warnings(self):
        class Typing:
            async def __aenter__(self):
                return None
            async def __aexit__(self, *args):
                pass
        self.ctx.typing = lambda: Typing()
        data = {'roles': [], 'channels': [], 'emojis': [], 'webhooks': [], 'messages': {}, 'member_roles': {},
                'warnings': ['Some data was unavailable.']}
        with patch('cogs.serverbackup.snapshot_server', AsyncMock(return_value=data)):
            await ServerBackup.create.callback(self.cog, self.ctx, 0)
        rows = await db.fetchall('SELECT creator_id,data FROM server_backups')
        self.assertEqual(rows[0][0], 2)
        self.assertIn('unavailable', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_restore_instructions_only_for_owner_and_valid_owned_id(self):
        self.ctx.author.send = AsyncMock()
        await db.execute('INSERT INTO server_backups VALUES (?,?,?,?,?,?)', '12345678', 1, 2, 100, 'Server', '{}')
        await ServerBackup.load.callback(self.cog, self.ctx, '12345678')
        instructions = str(self.ctx.author.send.await_args.kwargs['view'].to_components())
        self.assertIn('--bot-stopped --confirm-wipe', instructions)
        self.assertIn('will be deleted', instructions)
        self.ctx.author.send.reset_mock()
        await ServerBackup.load.callback(self.cog, self.ctx, '12345678`malicious')
        self.ctx.author.send.assert_not_awaited()
        self.ctx.author.id = 3
        await ServerBackup.load.callback(self.cog, self.ctx, '12345678')
        self.ctx.author.send.assert_not_awaited()

    async def test_discord_restore_requires_a_confirmation_before_maintenance(self):
        self.cog.bot.is_owner.return_value = True
        await db.execute('INSERT INTO server_backups VALUES (?,?,?,?,?,?)', '12345678', 1, 2, 100, 'Server', '{}')
        with patch('cogs.serverbackup.validate_snapshot'), patch('cogs.serverbackup.schedule_maintenance', new=AsyncMock()) as schedule:
            await ServerBackup.restore_from_discord.callback(self.cog, self.ctx, '12345678')
            view = self.ctx.send.await_args.kwargs['view']
            confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Restore')
            schedule.assert_not_awaited()
            interaction = SimpleNamespace(user=self.ctx.author, guild_id=1, response=SimpleNamespace(send_message=AsyncMock()))
            await confirm.callback(interaction)
            schedule.assert_awaited_once_with(self.cog.bot, interaction, {
                'kind': 'server', 'backup': '12345678', 'guild_id': 1, 'user_id': 2,
            })

    async def test_restore_callback_still_checks_owner_when_called_from_panel(self):
        await db.execute('INSERT INTO server_backups VALUES (?,?,?,?,?,?)', '12345678', 1, 2, 100, 'Server', '{}')
        await ServerBackup.restore_from_discord.callback(self.cog, self.ctx, '12345678')
        self.assertIn('Only the bot owner', str(self.ctx.send.await_args.kwargs['view'].to_components()))
