import asyncio
import datetime
import hashlib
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
from utils.legacy_ticket import legacy_panel_id
from utils.video_store import VideoStore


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

    async def test_imports_cases_warnings_and_invites_without_overwriting_newer_records(self):
        await db.execute('INSERT INTO moderation_cases VALUES (?,?,?,?,?,?,?)', 100, 2, 'new', 5, 6, 'local', 123)
        await db.execute('INSERT INTO moderation_case_counters VALUES (?,?)', 100, 5)
        await db.execute('INSERT INTO invite_stats (guild_id,user_id,joins) VALUES (?,?,?)', 100, 50, 7)
        await db.execute('INSERT INTO invited_by (guild_id,user_id,inviter_id,code) VALUES (?,?,?,?)', 100, 7, 50, 'new-code')
        record = {'reason': 'old warning', 'mod': '@everyone', 'date': '2026-01-01T00:00:00.000Z'}
        data = {
            'cases': {'cases': source_map([
                ['100-1', {'id': 1, 'type': 'ban', 'userId': '7', 'modId': '6', 'reason': 'source', 'date': '2026-01-01T00:00:00.000Z'}],
                ['100-2', {'id': 2, 'type': 'kick', 'userId': '7', 'modId': '6', 'reason': 'old', 'date': '2026-01-01T00:00:00.000Z'}],
            ]), 'caseCounter': source_map([['100', 3]])},
            'warns': source_map([['100-7', [record, record]]]),
            'invite_tracker': source_map([['100', source_map([
                ['7', {'inviterId': '50', 'code': 'old-code', 'joinedAt': 1767225600000}],
                ['8', {'inviterId': '50', 'code': 'source-code', 'joinedAt': 1767225600000}],
            ])]]),
        }
        await self.write_source(data)
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT reason FROM moderation_cases WHERE guild_id=? AND number=?', 100, 1), ('source',))
        self.assertEqual(await db.fetchone('SELECT reason FROM moderation_cases WHERE guild_id=? AND number=?', 100, 2), ('local',))
        self.assertEqual(await db.fetchone('SELECT next_number FROM moderation_case_counters WHERE guild_id=?', 100), (5,))
        self.assertEqual(await db.fetchone('SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?', 100, 7), (2,))
        self.assertEqual(await db.fetchone('SELECT mod_id FROM warnings LIMIT 1'), ('@everyone',))
        self.assertEqual(await db.fetchone('SELECT code FROM invited_by WHERE guild_id=? AND user_id=?', 100, 7), ('new-code',))
        self.assertEqual(await db.fetchone('SELECT code FROM invited_by WHERE guild_id=? AND user_id=?', 100, 8), ('source-code',))
        self.assertEqual(await db.fetchone('SELECT joins FROM invite_stats WHERE guild_id=? AND user_id=?', 100, 50), (8,))
        # A later explicit import keeps case numbers and does not double-count data.
        await self.write_source(data)
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?', 100, 7), (2,))
        self.assertEqual(await db.fetchone('SELECT joins FROM invite_stats WHERE guild_id=? AND user_id=?', 100, 50), (8,))
        self.assertEqual(await self.bot.get_cog('CaseBook').record(100, 'warn', 7, 6, 'next'), 6)

    async def test_notification_import_preserves_existing_jobs_and_delivery_limits(self):
        await db.execute('INSERT INTO notify_jobs (id,message,hour,minute,active) VALUES (?,?,?,?,?)', 'same', 'local', 8, 0, 0)
        await db.execute('INSERT INTO notify_targets VALUES (?,?,?,?,?,?)', 'orphan', 100, 201, 301, 'local-token', 1)
        target = {'guildId': '100', 'channelId': '202', 'webhookId': '302', 'webhookToken': 'synthetic-secret', 'everSent': True}
        base = {'message': 'source message', 'hour': 9, 'minute': 30, 'endAt': None, 'active': True,
                'lastSentDate': '2026-01-01', 'firesDate': '2026-01-01', 'firesToday': 2, 'targets': [target]}
        jobs = source_map([[name, {'id': name, **base}] for name in ('fresh', 'same', 'orphan')])
        await self.write_source({'notify_jobs': jobs})
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        self.assertNotIn('synthetic-secret', ' '.join(logs.output))
        self.assertEqual(await db.fetchone('SELECT message,active,last_date,fires_date,fires_today FROM notify_jobs WHERE id=?', 'fresh'),
                         ('source message', 1, '2026-01-01', '2026-01-01', 2))
        self.assertEqual(await db.fetchone('SELECT guild_id,channel_id,webhook_id,token,ever_sent FROM notify_targets WHERE job_id=?', 'fresh'),
                         (100, 202, 302, 'synthetic-secret', 1))
        self.assertEqual(await db.fetchone('SELECT message,active FROM notify_jobs WHERE id=?', 'same'), ('local', 0))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM notify_targets WHERE job_id=?', 'same'))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM notify_jobs WHERE id=?', 'orphan'))
        self.assertEqual(await db.fetchone('SELECT token FROM notify_targets WHERE job_id=?', 'orphan'), ('local-token',))
        notify = self.bot.get_cog('Notify')
        now = datetime.datetime(2026, 1, 1, 8, 30, tzinfo=datetime.timezone.utc)
        with patch.object(notify, 'send_target', new=AsyncMock()) as send:
            self.assertEqual(await notify.fire('fresh', 'scheduled', now), ('not_due', 0, 0))
            self.assertEqual(await notify.fire('fresh', 'start', now), ('daily_limit', 0, 0))
            send.assert_not_awaited()
        await self.write_source({'notify_jobs': jobs})
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT COUNT(*) FROM notify_targets WHERE job_id=?', 'fresh'), (1,))

    async def test_invite_timestamp_rehydrates_and_respects_newer_attribution(self):
        entry = {'inviterId': '50', 'code': 'source-code', 'joinedAt': 1767225600000}
        await self.write_source({'invite_tracker': source_map([['100', source_map([['8', entry]])]])})
        with patch('utils.postgres_preferences.logging.warning') as warning:
            await self.synchronize()
        warning.assert_not_called()
        tracker = self.bot.get_cog('Tracking')
        self.assertEqual(tracker.source_invite_times[100, 8], (50, 'source-code', 1767225600))
        member = SimpleNamespace(id=8, display_name='Member', joined_at=None)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=100), author=member, send=AsyncMock())
        await tracker.inviter.callback(tracker, ctx)
        self.assertIn('<t:1767225600:R>', str(ctx.send.await_args.kwargs['view'].to_components()))
        forbidden = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'test')
        rejoined = SimpleNamespace(id=8, guild=SimpleNamespace(id=100, invites=AsyncMock(side_effect=forbidden)))
        await tracker.on_member_join(rejoined)
        self.assertNotIn((100, 8), tracker.source_invite_times)
        await self.synchronize()
        member.joined_at = datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc)
        await tracker.inviter.callback(tracker, ctx)
        self.assertIn('<t:1798761600:R>', str(ctx.send.await_args.kwargs['view'].to_components()))
        member.joined_at = None
        await db.execute('UPDATE invited_by SET code=? WHERE guild_id=? AND user_id=?', 'newer-code', 100, 8)
        await tracker.inviter.callback(tracker, ctx)
        self.assertNotIn('Joined:', str(ctx.send.await_args.kwargs['view'].to_components()))
        with patch('utils.postgres_preferences.logging.warning') as warning:
            await self.synchronize()
        self.assertNotIn((100, 8), tracker.source_invite_times)
        self.assertTrue(any('invite_tracker.joined_at' in str(call) for call in warning.call_args_list))

    async def test_scraper_configuration_and_cursor_restore_without_overwriting_local_edits(self):
        await db.execute('INSERT INTO video_scrapers (guild_id,target_id,prefix) VALUES (?,?,?)', 101, 210, 'newer')
        await db.execute('INSERT INTO video_scraper_sources (guild_id,channel_id,operator_id,label) VALUES (?,?,?,?)',
                         101, 220, 42, 'local')
        source = {'enabled': True, 'targetChannelId': '201', 'schedule': {'count': 3, 'intervalMs': 7200000, 'randomize': False},
                  'renamePrefix': 'video', 'embedConfig': {'color': 0x123456, 'title': 'Title', 'description': '', 'footer': 'F' * 600},
                  'sources': [{'channelId': '202', 'label': 'Source'}, {'channelId': 'invalid', 'label': 'Invalid'}]}
        existing = {**source, 'targetChannelId': '211', 'sources': [{'channelId': '221', 'label': 'Old'}]}
        await self.write_source({'scraper_cursor': source_map([['100', source_map([['202', '900']])]]),
                                 'scraper_cfg': source_map([['100', source], ['101', existing]])})
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        self.assertIn('scraper_cfg.sources_need_verification', ' '.join(logs.output))
        scraper = self.bot.get_cog('VideoScraper')
        cfg = await scraper.config(100)
        self.assertEqual(cfg[:10], (1, 201, 3, 7200, 0, 'video', 'Title', '', 'F' * 600, 0x123456))
        self.assertEqual(await db.fetchone('SELECT operator_id,label,cursor,item_index FROM video_scraper_sources WHERE guild_id=?', 100),
                         (0, 'Source', 900, 1000000))
        self.assertEqual((await scraper.config(101))[1:2], (210,))
        self.assertEqual(await db.fetchall('SELECT channel_id,operator_id FROM video_scraper_sources WHERE guild_id=?', 101), [(220, 42)])
        await db.execute('UPDATE video_scrapers SET prefix=? WHERE guild_id=?', 'edited', 100)
        await self.synchronize()
        self.assertEqual((await scraper.config(100))[5], 'edited')
        await db.execute('UPDATE video_scraper_sources SET operator_id=? WHERE guild_id=?', 42, 100)
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        self.assertNotIn('scraper_cfg.sources_need_verification', ' '.join(logs.output))

    async def test_imported_scraper_survives_new_local_database_after_verification(self):
        source = {'enabled': True, 'targetChannelId': '201', 'sources': [{'channelId': '202', 'label': 'Source'}]}
        await self.write_source({'scraper_cfg': source_map([['100', source]]),
                                 'scraper_cursor': source_map([['100', source_map([['202', '900']])]])})
        await self.synchronize()
        scraper = self.bot.get_cog('VideoScraper')
        with patch.dict(os.environ, {'DATABASE_URL': self.url}):
            store = VideoStore()
        await store.initialize()
        scraper.store = store
        self.assertEqual(await store.fetchone('SELECT operator_id,cursor FROM video_scraper_sources WHERE guild_id=?', 100), (0, 900))
        await store.execute('UPDATE video_scraper_sources SET operator_id=? WHERE guild_id=?', 42, 100)
        await db.execute('DELETE FROM video_scraper_sources WHERE guild_id=?', 100)
        await db.execute('DELETE FROM video_scrapers WHERE guild_id=?', 100)
        with patch.dict(os.environ, {'DATABASE_URL': self.url}):
            fresh = VideoStore()
        try:
            await fresh.initialize()
            self.assertEqual((await fresh.fetchone('SELECT target_id FROM video_scrapers WHERE guild_id=?', 100)), (201,))
            self.assertEqual(await fresh.fetchone('SELECT operator_id,cursor FROM video_scraper_sources WHERE guild_id=?', 100), (42, 900))
        finally:
            await fresh.close()

    async def test_keto_imports_from_previously_applied_guild_revision(self):
        cfg = {'ketoConfig': source_map([
            ['100', {'enabled': True, 'deleteOriginal': True, 'channelIds': {'__type': 'Set', 'values': ['201', '202']}}],
            ['101', {'enabled': True, 'deleteOriginal': True, 'channelIds': None}], ['102', 'invalid'],
        ])}
        await self.write_source({'guild_configs': cfg})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        raw, updated = rows['guild_configs']
        digest = hashlib.sha256(('1\0' + updated + '\0' + raw).encode()).hexdigest()
        await db.execute('CREATE TABLE source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
        await db.execute('INSERT INTO source_import_revisions VALUES (?,?)', 'guild_configs', digest)
        await db.execute('INSERT INTO keto_settings VALUES (?,?,?,?)', 101, 0, 0, 0)
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        self.assertIn('guild_configs.ketoConfig.invalid_or_partial', ' '.join(logs.output))
        keto = self.bot.get_cog('Keto')
        self.assertEqual(keto.configs[100], {'enabled': True, 'delete': True, 'restricted': True, 'channels': {201, 202}})
        self.assertEqual(keto.configs[101], {'enabled': False, 'delete': False, 'restricted': False, 'channels': set()})
        await db.execute('UPDATE keto_settings SET enabled=0 WHERE guild_id=?', 100)
        await self.synchronize()
        self.assertFalse(keto.configs[100]['enabled'])

    async def test_age_settings_restore_after_previous_guild_import_and_refresh_caches(self):
        saved = {'logChannelId': '201', 'modRoleId': '301',
                 'channels': {'__type': 'Set', 'values': ['202']},
                 'requireAttach': {'__type': 'Set', 'values': ['203']},
                 'whitelist': {'__type': 'Set', 'values': []}}
        cfg = {'antiMinorsConfig': source_map([['100', saved], ['101', saved],
                                               ['102', {**saved, 'whitelist': {'__type': 'Set', 'values': ['9']}}]])}
        await self.write_source({'guild_configs': cfg})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        raw, updated = rows['guild_configs']
        digest = hashlib.sha256(('1\0' + updated + '\0' + raw).encode()).hexdigest()
        await db.execute('CREATE TABLE source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
        await db.execute('INSERT INTO source_import_revisions VALUES (?,?)', 'guild_configs', digest)
        await db.execute('INSERT INTO age_config VALUES (?,?,?)', 101, 900, None)
        await self.synchronize()
        age = self.bot.get_cog('AgeModeration')
        rules = self.bot.get_cog('ChannelRules')
        self.assertEqual(age.configs[100], (201, 301))
        self.assertIn((100, 202), age.channels)
        self.assertIn((100, 203), rules.required_media)
        self.assertEqual(age.configs[101], (900, None))
        self.assertNotIn((101, 202), age.channels)
        self.assertNotIn(102, age.configs)
        author = SimpleNamespace(id=9, bot=False, guild_permissions=discord.Permissions.none())
        for channel_id in (202, 203):
            message = SimpleNamespace(guild=SimpleNamespace(id=100), channel=SimpleNamespace(id=channel_id),
                                      author=author, content='hello', attachments=[], delete=AsyncMock())
            with patch.object(self.bot, 'get_context', new=AsyncMock(return_value=SimpleNamespace(prefix=None))):
                await rules.on_message(message)
            message.delete.assert_awaited_once()
        await db.execute('DELETE FROM age_channels WHERE guild_id=?', 100)
        await self.synchronize()
        self.assertNotIn((100, 202), age.channels)

    async def test_legacy_ticket_panel_restores_and_old_button_routes_to_matching_guild(self):
        panel = {'name': 'Support', 'description': 'Open a ticket', 'buttonLabel': 'Open', 'buttonColor': 'Success',
                 'categories': [{'name': 'Help', 'emoji': ''}], 'supportRoles': ['401'],
                 'categoryId': '201', 'transcriptChannelId': '202', 'panelChannelId': '203'}
        second = {**panel, 'name': 'General', 'categoryId': None, 'categories': []}
        cfg = {'_generalCfg': source_map([['100', {'ticketPanels': [panel, second], 'riskyPerms': ['unsupported'],
                                                  'ticketCounter': 42, 'noResponseMinutes': 30, 'inactivityMinutes': 240}]]),
               'ticketConfig': source_map([['100', {'modRoleId': '402', 'logChannelId': '202', 'categoryId': '204'}]])}
        await self.write_source({'guild_configs': cfg})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        raw, updated = rows['guild_configs']
        digest = hashlib.sha256(('1\0' + updated + '\0' + raw).encode()).hexdigest()
        await db.execute('CREATE TABLE source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
        await db.execute('INSERT INTO source_import_revisions VALUES (?,?)', 'guild_configs', digest)
        await self.synchronize()
        panel_id = legacy_panel_id(100, 0)
        ticket = self.bot.get_cog('TicketPanels')
        restored = await ticket.panel(100, panel_id)
        self.assertEqual((restored['name'], restored['parent'], restored['roles']), ('Support', 201, [401, 402]))
        self.assertEqual(restored['categories'], [{'name': 'Help', 'emoji': ''}])
        self.assertEqual((await ticket.panel(100, legacy_panel_id(100, 1)))['parent'], 204)
        self.assertEqual(await db.fetchone('SELECT no_response,inactivity,counter,log_channel FROM ticket_panel_settings WHERE guild_id=?', 100),
                         (30, 240, 42, 202))
        interaction = SimpleNamespace(type=discord.InteractionType.component, guild=SimpleNamespace(id=100),
                                      data={'custom_id': 'ticket_create:100:0:0'},
                                      response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        with patch.object(ticket, 'open_ticket', new=AsyncMock()) as opened:
            await ticket.on_interaction(interaction)
            opened.assert_not_awaited()
            self.assertIn('must be sent again', interaction.response.send_message.await_args.args[0])
            interaction.data['custom_id'] = 'ticket_create:100:1:default'
            await ticket.on_interaction(interaction)
            from cogs.ticketpanels import category_version
            opened.assert_awaited_once_with(interaction, legacy_panel_id(100, 1), 0,
                                            expected_version=category_version(await ticket.panel(100, legacy_panel_id(100, 1))))
            interaction.guild.id = 101
            await ticket.on_interaction(interaction)
            self.assertEqual(opened.await_count, 1)
            self.assertEqual(interaction.response.send_message.await_count, 2)
        restored['name'] = 'Changed locally'
        await db.execute('UPDATE ticket_panels SET data=? WHERE id=?', json.dumps(restored), panel_id)
        await db.execute('UPDATE ticket_panel_settings SET no_response=?,counter=? WHERE guild_id=?', 90, 45, 100)
        await self.write_source({'guild_configs': cfg})
        await self.synchronize()
        self.assertEqual((await ticket.panel(100, panel_id))['name'], 'Changed locally')
        self.assertEqual(await db.fetchone('SELECT no_response,counter FROM ticket_panel_settings WHERE guild_id=?', 100), (90, 45))

    async def test_security_import_preserves_exemptions_and_newer_configuration(self):
        secure = {'riskyRoles': {'roles': ['401'], 'action': 'ban'}, 'riskyPerms': ['Manage Roles'],
                  'securityWhitelist': {'users': ['501'], 'roles': ['502'], 'channels': []},
                  'actionLimits': {'ban': {'count': 2, 'seconds': 20}}, 'actionPunishments': {'ban': 'kick'}}
        cfg = {'_generalCfg': source_map([['100', secure], ['101', secure]])}
        await self.write_source({'guild_configs': cfg})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        raw, updated = rows['guild_configs']
        digest = hashlib.sha256(('1\0' + updated + '\0' + raw).encode()).hexdigest()
        await db.execute('CREATE TABLE source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
        await db.execute('INSERT INTO source_import_revisions VALUES (?,?)', 'guild_configs', digest)
        await db.execute('INSERT INTO risk_config (guild_id,action,permissions) VALUES (?,?,?)', 101, 'strip', '[]')
        await db.execute('INSERT INTO security_action_settings VALUES (?,?,?,?,?)', 101, 'ban', 8, 90, 'strip')
        await self.synchronize()
        risk = self.bot.get_cog('RiskSecurity')
        self.assertEqual(await risk.config(100), ('ban', {'manage_roles'}))
        self.assertEqual(await db.fetchall('SELECT role_id FROM risk_roles WHERE guild_id=?', 100), [(401,)])
        self.assertEqual(set(await db.fetchall('SELECT target_id,kind FROM risk_exemptions WHERE guild_id=?', 100)), {(501, 'user'), (502, 'role')})
        self.assertEqual(await db.fetchone('SELECT count,seconds,punishment FROM security_action_settings WHERE guild_id=? AND action=?', 100, 'ban'),
                         (2, 20, 'kick'))
        self.assertEqual(await risk.config(101), ('strip', set()))
        self.assertEqual(await db.fetchall('SELECT role_id FROM risk_roles WHERE guild_id=?', 101), [])
        self.assertEqual(await db.fetchone('SELECT count,seconds,punishment FROM security_action_settings WHERE guild_id=? AND action=?', 101, 'ban'),
                         (8, 90, 'strip'))
        self.assertTrue(await risk.exempt(SimpleNamespace(id=501, guild=SimpleNamespace(id=100)), []))
        self.assertTrue(await risk.exempt(SimpleNamespace(id=600, guild=SimpleNamespace(id=100)), [SimpleNamespace(id=502)]))
        await db.execute('UPDATE risk_config SET action=? WHERE guild_id=?', 'kick', 100)
        await self.write_source({'guild_configs': cfg})
        await self.synchronize()
        self.assertEqual((await risk.config(100))[0], 'kick')

    async def test_economy_cooldowns_restore_after_existing_revision_without_overwriting(self):
        data = source_map([['rob-100', 1767225600000], ['bankrupt-100', 1767225600000], ['rob-101', 1767225600000]])
        await self.write_source({'economy': data})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        raw, updated = rows['economy']
        digest = hashlib.sha256(('1\0' + updated + '\0' + raw).encode()).hexdigest()
        await db.execute('CREATE TABLE source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
        await db.execute('INSERT INTO source_import_revisions VALUES (?,?)', 'economy', digest)
        await db.execute('INSERT INTO economy_cooldowns VALUES (?,?,?)', 101, 'rob', 42)
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT used_at FROM economy_cooldowns WHERE user_id=? AND kind=?', 100, 'rob'), (1767225600,))
        self.assertEqual(await db.fetchone('SELECT used_at FROM economy_cooldowns WHERE user_id=? AND kind=?', 100, 'bankrupt'), (1767225600,))
        self.assertEqual(await db.fetchone('SELECT used_at FROM economy_cooldowns WHERE user_id=? AND kind=?', 101, 'rob'), (42,))
        await db.execute('UPDATE economy_cooldowns SET used_at=? WHERE user_id=? AND kind=?', 84, 100, 'rob')
        await self.write_source({'economy': data})
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT used_at FROM economy_cooldowns WHERE user_id=? AND kind=?', 100, 'rob'), (84,))

    async def test_timezone_aliases_restore_and_work_in_commands(self):
        cfg = {'userTimezones': source_map([['100', 'europe/rome'], ['101', '+0530'],
                                            ['102', 'private-invalid-zone'], ['103', 'utc']])}
        await self.write_source({'guild_configs': cfg})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        raw, updated = rows['guild_configs']
        digest = hashlib.sha256(('1\0' + updated + '\0' + raw).encode()).hexdigest()
        await db.execute('CREATE TABLE source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
        await db.execute('INSERT INTO source_import_revisions VALUES (?,?)', 'guild_configs', digest)
        await db.execute('INSERT INTO user_tz VALUES (?,?)', 100, 'Asia/Tokyo')
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        self.assertNotIn('private-invalid-zone', ' '.join(logs.output))
        self.assertIn('guild_configs.userTimezones.invalid_zone', ' '.join(logs.output))
        self.assertEqual(await db.fetchone('SELECT zone FROM user_tz WHERE user_id=?', 100), ('Asia/Tokyo',))
        self.assertEqual(await db.fetchone('SELECT zone FROM user_tz WHERE user_id=?', 101), ('+05:30',))
        self.assertEqual(await db.fetchone('SELECT zone FROM user_tz WHERE user_id=?', 103), ('UTC',))
        self.assertIsNone(await db.fetchone('SELECT zone FROM user_tz WHERE user_id=?', 102))
        ctx = SimpleNamespace(author=SimpleNamespace(id=101), send=AsyncMock())
        misc = self.bot.get_cog('Misc')
        await misc.timezone.callback(misc, ctx, target=None)
        self.assertIn('UTC+0530', str(ctx.send.await_args.kwargs['view'].to_components()))
        ctx.guild = SimpleNamespace(chunked=True, members=[SimpleNamespace(id=101, display_name='Member')])
        shortcut = self.bot.get_cog('SourceShortcuts')
        await shortcut.tzlist.callback(shortcut, ctx)
        self.assertIn('UTC+05:30', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_legacy_custom_messages_restore_without_enabling_perks(self):
        guild = {'customMessages': {'boost': 'old boost', 'unboost': 'goodbye {user}', 'ping': '{user}'}}
        bot = {'customMessages': {'boost': 'new boost {user}'}, 'perksSystemConfig': {'sourceGuildId': '100'}}
        await self.write_source({'guild_configs': guild, 'bot_config': bot})
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT enabled,boost_message,unboost_message,ping_message FROM perks_settings WHERE id=1'),
                         (0, 'new boost {user}', 'goodbye {user}', '{user}'))
        await db.execute('UPDATE perks_settings SET boost_message=? WHERE id=1', 'local message')
        await self.write_source({'bot_config': bot})
        await self.synchronize()
        self.assertEqual(await db.fetchone('SELECT enabled,boost_message FROM perks_settings WHERE id=1'), (0, 'local message'))

    async def test_warning_diagnostics_do_not_expose_private_values(self):
        records = [42, {'date': '2026-01-01', 'mod': 'moderator'},
                   {'reason': 'private text', 'date': 'invalid-private-date', 'mod': 'moderator'},
                   {'reason': 'private text', 'date': '2026-01-01', 'mod': None},
                   {'reason': 'valid', 'date': '2026-01-01', 'mod': 'moderator'}]
        await self.write_source({'warns': source_map([['100-7', records]])})
        with self.assertLogs(level='WARNING') as logs:
            await self.synchronize()
        output = ' '.join(logs.output)
        for category in ('invalid_shape', 'invalid_reason', 'invalid_date', 'invalid_moderator'):
            self.assertIn('warns.records.' + category, output)
        self.assertNotIn('private text', output)
        self.assertNotIn('invalid-private-date', output)
        self.assertEqual(await db.fetchone('SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?', 100, 7), (1,))


if __name__ == '__main__':
    unittest.main()
