import os
import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from utils import db
from utils.serverrestore import RestoreBlocked, prepare_restore, restore, validate_snapshot


def backup():
    return {'version': 1, 'source_id': 123456789012345678, 'name': 'Example', 'roles': [], 'channels': [],
            'everyone': 0, 'member_roles': {}, 'emojis': [], 'webhooks': [], 'messages': {},
            'images': {'icon': None, 'banner': None, 'splash': None}, 'warnings': [],
            'settings': {'verification': 0, 'notifications': 0, 'content_filter': 0, 'afk_timeout': 300,
                         'afk_channel': None, 'system_channel': None, 'locale': 'en-US'}}


class OfflineRestoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.gid = 123456789012345678
        self.everyone = SimpleNamespace(id=self.gid, managed=False, edit=AsyncMock())
        self.channel = SimpleNamespace(id=223456789012345678, delete=AsyncMock())
        self.guild = SimpleNamespace(id=self.gid, owner_id=1, default_role=self.everyone,
            features=[],
            me=SimpleNamespace(guild_permissions=SimpleNamespace(administrator=True)),
            fetch_roles=AsyncMock(return_value=[self.everyone]), fetch_channels=AsyncMock(return_value=[self.channel]),
            fetch_emojis=AsyncMock(return_value=[]), webhooks=AsyncMock(return_value=[]), active_threads=AsyncMock(return_value=[]),
            edit=AsyncMock(), filesize_limit=10_000)

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    def test_rejects_invalid_or_incomplete_data(self):
        data = backup()
        data['warnings'] = ['A channel was unavailable.']
        with self.assertRaises(RestoreBlocked):
            validate_snapshot(data)
        data = backup()
        data['channels'] = [{'id': 4, 'type': 0, 'name': 'room', 'parent_id': 99}]
        with self.assertRaises(RestoreBlocked):
            validate_snapshot(data)

    async def test_configuration_reference_blocks_before_deleting_or_snapshotting(self):
        await db.execute('CREATE TABLE channel_config (guild_id INTEGER, channel_id INTEGER)')
        await db.execute('INSERT INTO channel_config VALUES (?,?)', self.gid, self.channel.id)
        with patch('utils.serverrestore.snapshot_server', AsyncMock()) as snapshot:
            with self.assertRaisesRegex(RestoreBlocked, 'channel_config'):
                await prepare_restore(self.guild, db.DB_PATH, backup())
        snapshot.assert_not_awaited()
        self.channel.delete.assert_not_awaited()

    async def test_threads_block_restore_before_deleting(self):
        self.guild.active_threads.return_value = [object()]
        with self.assertRaisesRegex(RestoreBlocked, 'threads'):
            await prepare_restore(self.guild, db.DB_PATH, backup())
        self.channel.delete.assert_not_awaited()

    async def test_unmapped_member_overwrite_blocks_before_deleting(self):
        data = backup()
        data['channels'] = [{'id': 333333333333333333, 'type': 0, 'name': 'room', 'parent_id': None,
            'position': 0, 'slowmode': 0, 'user_limit': 0, 'bitrate': None,
            'overwrites': [{'id': 444444444444444444, 'role': False, 'allow': 0, 'deny': 0}]}]
        import discord
        self.guild.fetch_member = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'missing'))
        with self.assertRaisesRegex(RestoreBlocked, 'member used in a channel overwrite'):
            await prepare_restore(self.guild, db.DB_PATH, data)
        self.channel.delete.assert_not_awaited()

    async def test_success_uses_safety_snapshot_before_replacement(self):
        safety = {'source_id': self.gid, 'warnings': []}
        with patch('utils.serverrestore.snapshot_server', AsyncMock(return_value=safety)) as snap, \
             patch('utils.serverrestore.write_safety_backup', return_value=Path('data/restore-safety/snapshot.json')):
            result = await restore(self.guild, db.DB_PATH, backup())
        self.assertEqual(str(result), 'data/restore-safety/snapshot.json')
        snap.assert_awaited_once()
        self.channel.delete.assert_awaited_once()
        self.everyone.edit.assert_awaited_once()
        self.guild.edit.assert_awaited_once()

    async def test_discord_failure_reports_safety_backup_and_stops(self):
        self.channel.delete.side_effect = RuntimeError('connection lost')
        with patch('utils.serverrestore.snapshot_server', AsyncMock(return_value={'source_id': self.gid, 'warnings': []})), \
             patch('utils.serverrestore.write_safety_backup', return_value=Path('data/restore-safety/snapshot.json')):
            with self.assertRaisesRegex(RestoreBlocked, 'safety snapshot'):
                await restore(self.guild, db.DB_PATH, backup())
        self.everyone.edit.assert_not_awaited()
        self.guild.edit.assert_not_awaited()

    async def test_rebuild_maps_roles_channels_messages_and_members(self):
        import discord
        data = backup()
        data['roles'] = [{'id': 20, 'name': 'Members', 'permissions': 0, 'position': 1, 'colour': 0,
                          'managed': False, 'hoist': False, 'mentionable': False},
                         {'id': 21, 'name': 'Managed', 'permissions': 0, 'position': 2, 'colour': 0,
                          'managed': True, 'hoist': False, 'mentionable': False}]
        base = {'topic': None, 'nsfw': False, 'slowmode': 0, 'bitrate': None, 'user_limit': 0, 'rtc_region': None}
        data['channels'] = [dict(base, id=30, type=4, name='Category', position=0, parent_id=None, overwrites=[]),
                            dict(base, id=31, type=0, name='room', position=0, parent_id=30,
                                 overwrites=[{'id': 20, 'role': True, 'allow': 1024, 'deny': 0},
                                             {'id': 21, 'role': True, 'allow': 0, 'deny': 1024}])]
        data['member_roles'] = {'50': [20]}
        data['emojis'] = [{'name': 'example', 'data': base64.b64encode(b'emoji').decode()}]
        data['webhooks'] = [{'name': 'Hook', 'channel_id': 31, 'avatar': None}]
        data['messages'] = {'31': [{'name': 'Person', 'content': 'Hello', 'avatar': None, 'links': [], 'embeds': [],
                                   'files': [{'name': 'a.png', 'data': base64.b64encode(b'image').decode()}]}]}
        validate_snapshot(data)
        role = discord.Object(100, type=discord.Role)
        managed_role = discord.Object(101, type=discord.Role)
        category = discord.Object(200, type=discord.CategoryChannel)
        hook = SimpleNamespace(send=AsyncMock(), delete=AsyncMock())
        channel = SimpleNamespace(create_webhook=AsyncMock(side_effect=[object(), hook]))
        member = SimpleNamespace(add_roles=AsyncMock())
        self.guild.create_role = AsyncMock(return_value=role)
        self.guild.create_category = AsyncMock(return_value=category)
        self.guild.create_text_channel = AsyncMock(return_value=channel)
        self.guild.create_custom_emoji = AsyncMock()
        prepared = ([], [], [], {21: managed_role}, {50: member}, Path('data/restore-safety/snapshot.json'))
        with patch('utils.serverrestore.prepare_restore', AsyncMock(return_value=prepared)):
            await restore(self.guild, db.DB_PATH, data)
        self.assertIs(self.guild.create_text_channel.await_args.kwargs['category'], category)
        self.assertIn(role, self.guild.create_text_channel.await_args.kwargs['overwrites'])
        self.assertIn(managed_role, self.guild.create_text_channel.await_args.kwargs['overwrites'])
        member.add_roles.assert_awaited_once_with(role, reason='Offline server backup restore')
        self.guild.create_custom_emoji.assert_awaited_once()
        self.assertEqual(hook.send.await_args.kwargs['content'], 'Hello')
        self.assertFalse(hook.send.await_args.kwargs['allowed_mentions'].everyone)
        hook.delete.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
