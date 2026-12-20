import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import psycopg
import cogs
from discord.ext import commands

import test_postgres_restore as pg_fixture
from utils import db, postgres_preferences, postgres_restore


def source_map(entries):
    return {'__type': 'Map', 'entries': entries}


@unittest.skipUnless(pg_fixture.PG_BIN and os.geteuid() != 0, 'PostgreSQL binaries and a non-root user required')
class PreferenceIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        pg_fixture.PostgreSQLIntegrationTests.setUpClass()
        cls.url = pg_fixture.PostgreSQLIntegrationTests.url

    @classmethod
    def tearDownClass(cls):
        pg_fixture.PostgreSQLIntegrationTests.tearDownClass()

    async def asyncSetUp(self):
        # Extension unload removes modules from sys.modules; preserve other
        # tests' imported classes and their patch targets in the shared runner.
        self.cog_modules = {name: module for name, module in sys.modules.items() if name.startswith('cogs.')}
        self.cog_attributes = {name: getattr(cogs, name) for name in vars(cogs) if not name.startswith('_')}
        self.previous_cwd = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        await self.load_bot()
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('DROP TABLE IF EXISTS liability_db_read_kv')
            await conn.execute('DROP TABLE IF EXISTS bot_kv')
            await conn.execute('CREATE TABLE bot_kv ("key" TEXT PRIMARY KEY, "value" TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT NOW())')

    async def load_bot(self):
        self.bot = commands.Bot(command_prefix=',', intents=discord.Intents.default(), help_command=None)
        await self.bot._async_setup_hook()
        self.bot.application_info = AsyncMock(side_effect=RuntimeError('offline test'))
        root = Path(__file__).resolve().parent.parent
        for path in sorted((root / 'cogs').glob('*.py')):
            if not path.name.startswith('_'):
                await self.bot.load_extension(f'cogs.{path.stem}')

    async def unload_bot(self):
        for name in list(self.bot.extensions)[::-1]:
            await self.bot.unload_extension(name)
        await self.bot.close()

    async def asyncTearDown(self):
        await self.unload_bot()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous_cwd)
        self.directory.cleanup()
        for name in list(sys.modules):
            if name.startswith('cogs.'):
                del sys.modules[name]
        sys.modules.update(self.cog_modules)
        for name in list(vars(cogs)):
            if not name.startswith('_') and name not in self.cog_attributes:
                delattr(cogs, name)
        for name, value in self.cog_attributes.items():
            setattr(cogs, name, value)

    async def write_source(self, values):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            for key, value in values.items():
                await conn.execute('INSERT INTO bot_kv ("key", "value", updated_at) VALUES (%s,%s,NOW()) '
                                   'ON CONFLICT ("key") DO UPDATE SET "value"=excluded."value", updated_at=NOW()',
                                   (key, json.dumps(value)))

    async def synchronize(self):
        with patch.dict(os.environ, {'DATABASE_URL': self.url}):
            await postgres_preferences.synchronize(self.bot)

    async def test_import_caches_and_247_survive_restart_without_overwriting_later_edits(self):
        cfg = {
            'customCommands': source_map([['100-hi', 'hello {user}']]),
            'autoResponders': source_map([['100', [{'trigger': 'ping', 'response': 'pong', 'exact': True}]]]),
            'welcomeConfig': source_map([['100', {'channelId': '201', 'message': 'Hello {user} in {server}'}]]),
            'joinToCreate': source_map([['100', {'triggerVcId': '202', 'categoryId': '203'}]]),
            'starboardConfig': source_map([['100', {'channelId': '204', 'threshold': 4}]]),
            'moderationEnabled': source_map([['100', False]]),
            'ignoreList': source_map([['100', {'__type': 'Set', 'values': ['50']}]]),
            'blacklistWords': source_map([['100', {'__type': 'Set', 'values': ['bad phrase']}]]),
            'antinukeConfig': source_map([['100', {'enabled': True, 'punishment': 'kick', 'threshold': 3,
                                                   'recovery': False, 'whitelist': {'__type': 'Set', 'values': ['51']},
                                                   'extraOwners': {'__type': 'Set', 'values': ['52']}, 'modules': {'ban': False}}]]),
            'filterConfig': source_map([['100', {'enabled': True, 'links': True,
                                                'punishments': {'links': {'type': 'mute', 'minutes': 5}}}]]),
            'automodExempt': source_map([['100', {'roles': {'__type': 'Set', 'values': ['53']},
                                                 'channels': {'__type': 'Set', 'values': ['54']}}]]),
            '_generalCfg': source_map([['100', {'securityWhitelist': {'channels': ['55']}}]]),
        }
        await self.write_source({'guild_configs': cfg, 'music_247': source_map([['100', '205']]),
                                 'bot_vc_last': source_map([['101', '206']])})
        await self.synchronize()
        self.assertEqual(self.bot.get_cog('CustomCommands').responses[100, 'hi'], 'hello {user}')
        self.assertEqual(self.bot.get_cog('Automation').phrase_responders[100]['ping'], ('pong', True))
        self.assertFalse(self.bot.get_cog('CommandPolicy').moderation_enabled[100])
        self.assertEqual(self.bot.get_cog('CommandPolicy').ignored_users[100], {50})
        self.assertEqual(self.bot.get_cog('WordBlacklist').words[100], {'bad phrase'})
        security = self.bot.get_cog('Security')
        self.assertFalse(await security.module_enabled(100, 'ban'))
        self.assertTrue(await security.module_enabled(100, 'kick'))
        self.assertEqual(await db.fetchone('SELECT enabled,punishment FROM antinuke WHERE guild_id=?', 100), (1, 'kick'))
        self.assertEqual(await db.fetchone('SELECT user_id FROM whitelist WHERE guild_id=?', 100), (51,))
        self.assertEqual(await db.fetchone('SELECT user_id FROM extraowners WHERE guild_id=?', 100), (52,))
        source_filter = self.bot.get_cog('SourceFilter').configs[100]
        self.assertEqual((source_filter['enabled'], source_filter['links'], source_filter['punishments']['links']), (True, True, 5))
        self.assertEqual((source_filter['roles'], source_filter['channels']), ([53], [54, 55]))
        self.assertEqual(await db.fetchone('SELECT creator_id,category_id,shortcut FROM vm_config WHERE guild_id=?', 100), (202, 203, 1))
        self.assertEqual(await db.fetchone('SELECT channel_id,threshold FROM starboard_config WHERE guild_id=?', 100), (204, 4))
        greeting = await db.fetchone('SELECT channel_id,data FROM greetings WHERE guild_id=?', 100)
        self.assertEqual(greeting[0], 201)
        self.assertEqual(json.loads(greeting[1])['message'], 'Hello {user.mention} in {guild.name}')
        music = self.bot.get_cog('Music')
        self.assertEqual(music.settings[100]['stay_channel'], 205)
        channel = SimpleNamespace(id=205, type=discord.ChannelType.voice,
                                  permissions_for=Mock(return_value=SimpleNamespace(view_channel=True, connect=True)))
        guild = SimpleNamespace(id=100, me=SimpleNamespace(voice=None), get_channel=Mock(return_value=channel),
                                change_voice_state=AsyncMock())
        music._node_task.cancel()
        await asyncio.gather(music._node_task, return_exceptions=True)
        with patch.object(self.bot, 'get_guild', return_value=guild), patch.object(self.bot, 'wait_until_ready', new=AsyncMock()), patch('cogs.music.STAY_RETURN_DELAY', 0):
            await music.restore_stay_channels()
            await music._stay_returns[100]
        guild.change_voice_state.assert_awaited_once_with(channel=channel, self_deaf=True)
        last_channel = SimpleNamespace(id=206, type=discord.ChannelType.voice,
                                       permissions_for=Mock(return_value=SimpleNamespace(view_channel=True, connect=True)))
        last_guild = SimpleNamespace(id=101, me=SimpleNamespace(voice=None), get_channel=Mock(return_value=last_channel),
                                     change_voice_state=AsyncMock())
        with patch.object(self.bot, 'get_guild', side_effect=lambda gid: {100: guild, 101: last_guild}.get(gid)), \
                patch.object(self.bot, 'wait_until_ready', new=AsyncMock()):
            await music.restore_last_channels()
        last_guild.change_voice_state.assert_awaited_once_with(channel=last_channel, self_deaf=True)
        member = SimpleNamespace(id=42, guild=last_guild)
        with patch.object(type(self.bot), 'user', new_callable=unittest.mock.PropertyMock, return_value=SimpleNamespace(id=42)):
            await music.on_voice_state_update(member, SimpleNamespace(channel=last_channel), SimpleNamespace(channel=None))
        self.assertIsNone(await db.fetchone('SELECT channel_id FROM voice_last_channels WHERE guild_id=?', 101))

        # A normal subsequent start leaves newer local edits alone.
        await db.execute('UPDATE custom_responses SET response=? WHERE guild_id=? AND name=?', 'newer', 100, 'hi')
        await self.unload_bot()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        await db.init()
        await self.load_bot()
        await self.synchronize()
        self.assertEqual((await db.fetchone('SELECT response FROM custom_responses WHERE guild_id=?', 100))[0], 'newer')
        self.assertEqual(self.bot.get_cog('CustomCommands').responses[100, 'hi'], 'newer')
        self.assertTrue(self.bot.get_cog('Music').settings[100]['stay'])
        self.assertIsNone(await db.fetchone('SELECT channel_id FROM voice_last_channels WHERE guild_id=?', 101))
        # Explicitly restoring the same source again creates a new revision.
        await self.write_source({'guild_configs': cfg})
        await self.synchronize()
        self.assertEqual(self.bot.get_cog('CustomCommands').responses[100, 'hi'], 'hello {user}')

    async def test_failed_import_rolls_back_and_preserves_sqlite(self):
        await db.execute('INSERT INTO custom_responses VALUES (?,?,?)', 100, 'hi', 'original')
        await db.execute("CREATE TRIGGER fail_import BEFORE INSERT ON music_settings BEGIN SELECT RAISE(ABORT,'test'); END")
        await self.write_source({'guild_configs': {'customCommands': source_map([['100-hi', 'changed']])},
                                 'music_247': source_map([['100', '205']])})
        with self.assertLogs(level='ERROR'):
            await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT response FROM custom_responses WHERE guild_id=?', 100), ('original',))
        self.assertEqual(await db.fetchone("SELECT name FROM sqlite_master WHERE name='source_import_revisions'"), None)

    async def test_invalid_key_does_not_prevent_other_preferences_or_expose_data(self):
        await self.write_source({'music_247': source_map([['100', '205']])})
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('INSERT INTO bot_kv ("key","value") VALUES (%s,%s)', ('guild_configs', 'secret invalid data'))
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT stay,stay_channel FROM music_settings WHERE guild_id=?', 100), (1, 205))
        self.assertNotIn('secret', ' '.join(logs.output))
        self.assertIsNone(await db.fetchone('SELECT revision FROM source_import_revisions WHERE key=?', 'guild_configs'))

    async def test_postgres_failure_does_not_modify_sqlite_or_log_connection_details(self):
        await db.execute('INSERT INTO custom_responses VALUES (?,?,?)', 100, 'hi', 'original')
        with patch('utils.postgres_preferences.fetch_source', new=AsyncMock(side_effect=psycopg.OperationalError('secret'))):
            with self.assertLogs(level='ERROR') as logs:
                await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT response FROM custom_responses WHERE guild_id=?', 100), ('original',))
        self.assertNotIn('secret', ' '.join(logs.output))

    async def test_separate_postgres_table_populates_caches_on_startup(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('ALTER TABLE bot_kv DROP COLUMN updated_at')
        data = {'music_247': json.dumps(source_map([['100', '205']])),
                'guild_configs': json.dumps({'customCommands': source_map([['100-hi', 'hello']])})}
        result = await postgres_restore.restore(self.url, data, AsyncMock())
        self.assertTrue(result.separate)
        await self.synchronize()
        self.assertEqual(self.bot.get_cog('CustomCommands').responses[100, 'hi'], 'hello')
        self.assertEqual(self.bot.get_cog('Music').settings[100]['stay_channel'], 205)


if __name__ == '__main__':
    unittest.main()
