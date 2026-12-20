import contextlib
import gzip
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import patch

import discord
from tools import import_legacy
from cogs.ownerextras import OwnerExtras
from utils import db
from utils.maintenance import maintenance_command


def legacy_map(entries):
    return {'__type': 'Map', 'entries': entries}


class LegacyImportTests(unittest.TestCase):
    def setUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        os.chdir(self.root)
        Path('data').mkdir()
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            conn.executescript('''
                CREATE TABLE guilds (guild_id INTEGER PRIMARY KEY, prefix TEXT);
                CREATE TABLE user_prefixes (user_id INTEGER PRIMARY KEY, prefix TEXT);
                CREATE TABLE premium (guild_id INTEGER PRIMARY KEY, expires INTEGER);
                CREATE TABLE economy_accounts (user_id INTEGER PRIMARY KEY, wallet INTEGER DEFAULT 0, bank INTEGER DEFAULT 0,
                    daily INTEGER DEFAULT 0, weekly INTEGER DEFAULT 0, monthly INTEGER DEFAULT 0, work INTEGER DEFAULT 0, crime INTEGER DEFAULT 0);
                CREATE TABLE levels (guild_id INTEGER, user_id INTEGER, level INTEGER, xp INTEGER, total INTEGER, PRIMARY KEY(guild_id,user_id));
                CREATE TABLE birthdays (user_id INTEGER PRIMARY KEY, day INTEGER, month INTEGER);
                CREATE TABLE autoroles (guild_id INTEGER, role_id INTEGER, PRIMARY KEY(guild_id,role_id));
                CREATE TABLE leveling_config (guild_id INTEGER PRIMARY KEY, enabled INTEGER, style TEXT);
                CREATE TABLE ping_on_join (guild_id INTEGER PRIMARY KEY, enabled INTEGER);
                CREATE TABLE ping_on_join_channels (guild_id INTEGER, channel_id INTEGER, PRIMARY KEY(guild_id,channel_id));
                CREATE TABLE afk (guild_id INTEGER, user_id INTEGER, reason TEXT, since INTEGER, PRIMARY KEY(guild_id,user_id));
                CREATE TABLE highlights (user_id INTEGER, word TEXT, PRIMARY KEY(user_id,word));
                CREATE TABLE birthday_channels (guild_id INTEGER PRIMARY KEY, channel_id INTEGER);
                CREATE TABLE user_tz (user_id INTEGER PRIMARY KEY, zone TEXT);
                CREATE TABLE custom_responses (guild_id INTEGER, name TEXT, response TEXT, PRIMARY KEY(guild_id,name));
                CREATE TABLE custom_aliases (guild_id INTEGER, name TEXT, target TEXT, PRIMARY KEY(guild_id,name));
                CREATE TABLE phrase_responders (guild_id INTEGER, trigger TEXT, response TEXT, exact INTEGER, PRIMARY KEY(guild_id,trigger));
            ''')
            conn.execute('INSERT INTO economy_accounts(user_id,wallet) VALUES (1,999)')
            conn.execute('INSERT INTO ping_on_join VALUES (100,0)')
            conn.execute('INSERT INTO ping_on_join_channels VALUES (100,201)')
        source = {'economy': legacy_map([['1', 100], ['daily-1', 1000]]),
                  'xp': legacy_map([['100-1', {'level': 1, 'xp': 50}]]),
                  'afk': legacy_map([['100-1', {'reason': 'away', 'since': 10000}]]),
                  'highlights': legacy_map([['1', {'__type': 'Set', 'values': ['hello']}]]),
                  'birthdays': legacy_map([['1', {'day': 2, 'month': 3}]]),
                  'guild_configs': {'autoroles': legacy_map([['100', '200']]),
                                    'levelingEnabled': legacy_map([['100', True]]),
                                    'pingOnJoinConfig': legacy_map([['100', {'enabled': True, 'channels': ['202']}],
                                                                   ['101', {'enabled': True, 'channels': ['203']}]])},
                  'polls': legacy_map([['55', {'question': 'private fixture'}]])}
        self.export = self.root / 'legacy.json'
        self.export.write_text(json.dumps({'data': {key: json.dumps(value) for key, value in source.items()}}))
        self.before = self.export.read_bytes()

    def tearDown(self):
        os.chdir(self.old)
        self.directory.cleanup()

    def run_import(self, *args):
        with patch.object(import_legacy, 'ROOT', self.root), patch.object(sys, 'argv', ['import_legacy.py', str(self.export), *args]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return import_legacy.main()

    def test_preview_and_fail_closed_partial_import(self):
        data = import_legacy.read_export(self.export)
        plan, unsupported = import_legacy.build_plan(data)
        self.assertEqual(unsupported['polls'], 1)
        self.assertEqual({category for category, _, _ in plan}, {'economy', 'xp', 'birthdays', 'autoroles', 'leveling', 'ping_on_join', 'afk', 'highlights'})
        self.assertEqual(self.run_import(), 0)
        self.assertEqual(self.run_import('--apply', '--bot-stopped'), 1)
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM levels').fetchone()[0], 0)
        self.assertFalse(Path('data/restore-safety').exists())

    def test_compressed_source_export_is_read_without_changes(self):
        compressed = self.root / 'legacy.json.gz'
        compressed.write_bytes(gzip.compress(self.export.read_bytes()))
        self.assertEqual(import_legacy.read_export(compressed), import_legacy.read_export(self.export))

    def test_partial_import_preserves_existing_data_and_saves_backup(self):
        self.assertEqual(self.run_import('--apply', '--bot-stopped', '--allow-partial'), 0)
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            self.assertEqual(conn.execute('SELECT wallet FROM economy_accounts WHERE user_id=1').fetchone()[0], 999)
            self.assertEqual(conn.execute('SELECT level,xp,total FROM levels WHERE guild_id=100 AND user_id=1').fetchone(), (1, 38, 138))
            self.assertEqual(conn.execute('SELECT day,month FROM birthdays WHERE user_id=1').fetchone(), (2, 3))
            self.assertEqual(conn.execute('SELECT role_id FROM autoroles WHERE guild_id=100').fetchone()[0], 200)
            self.assertEqual(conn.execute('SELECT channel_id FROM ping_on_join_channels WHERE guild_id=100').fetchall(), [(201,)])
            self.assertEqual(conn.execute('SELECT enabled FROM ping_on_join WHERE guild_id=101').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT reason,since FROM afk WHERE guild_id=100 AND user_id=1').fetchone(), ('away', 10))
            self.assertEqual(conn.execute('SELECT word FROM highlights WHERE user_id=1').fetchone()[0], 'hello')
        self.assertEqual(len(list(Path('data/restore-safety').glob('legacy-import-*.db'))), 1)
        self.assertEqual(self.export.read_bytes(), self.before)
        self.assertEqual(self.run_import('--apply', '--bot-stopped', '--allow-partial'), 0)
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM levels').fetchone()[0], 1)

    def test_confirmed_overwrite_replaces_matching_data_and_keeps_unrelated_fields(self):
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            conn.execute('UPDATE economy_accounts SET bank=77,work=321 WHERE user_id=1')
            conn.execute('INSERT INTO levels VALUES (100,1,5,10,999)')
            conn.execute('INSERT INTO autoroles VALUES (100,201)')
            conn.execute("INSERT INTO leveling_config VALUES (100,0,'Fancy')")
            conn.execute("INSERT INTO highlights VALUES (1,'old')")
        self.assertEqual(self.run_import('--apply', '--bot-stopped', '--allow-partial', '--overwrite'), 0)
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            self.assertEqual(conn.execute('SELECT wallet,bank,daily,work FROM economy_accounts WHERE user_id=1').fetchone(), (100, 77, 1, 321))
            self.assertEqual(conn.execute('SELECT level,xp,total FROM levels WHERE guild_id=100 AND user_id=1').fetchone(), (1, 38, 138))
            self.assertEqual(conn.execute('SELECT role_id FROM autoroles WHERE guild_id=100').fetchall(), [(200,)])
            self.assertEqual(conn.execute('SELECT channel_id FROM ping_on_join_channels WHERE guild_id=100').fetchall(), [(202,)])
            self.assertEqual(conn.execute('SELECT enabled FROM ping_on_join WHERE guild_id=100').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT enabled,style FROM leveling_config WHERE guild_id=100').fetchone(), (1, 'Fancy'))
            self.assertEqual(conn.execute('SELECT word FROM highlights WHERE user_id=1').fetchall(), [('hello',)])
        backups = list(Path('data/restore-safety').glob('legacy-import-*.db'))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(backup.execute('SELECT wallet,bank FROM economy_accounts WHERE user_id=1').fetchone(), (999, 77))
            self.assertEqual(backup.execute('SELECT role_id FROM autoroles WHERE guild_id=100').fetchall(), [(201,)])
        self.assertEqual(self.export.read_bytes(), self.before)

    def test_overwrite_rejects_invalid_highlight_set_without_deleting_existing_data(self):
        source = {'highlights': legacy_map([['1', ['valid', 42]]])}
        self.export.write_text(json.dumps({'data': {key: json.dumps(value) for key, value in source.items()}}))
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            conn.execute("INSERT INTO highlights VALUES (1,'old')")
        self.assertEqual(self.run_import('--apply', '--bot-stopped', '--allow-partial', '--overwrite'), 0)
        with closing(sqlite3.connect('data/liability.db')) as conn:
            self.assertEqual(conn.execute('SELECT word FROM highlights WHERE user_id=1').fetchall(), [('old',)])

    def test_failed_overwrite_rolls_back_all_changes(self):
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            conn.execute("CREATE TRIGGER fail_level BEFORE INSERT ON levels BEGIN SELECT RAISE(ABORT, 'failure'); END")
        self.assertEqual(self.run_import('--apply', '--bot-stopped', '--allow-partial', '--overwrite'), 1)
        with closing(sqlite3.connect('data/liability.db')) as conn:
            self.assertEqual(conn.execute('SELECT wallet FROM economy_accounts WHERE user_id=1').fetchone()[0], 999)
        self.assertEqual(len(list(Path('data/restore-safety').glob('legacy-import-*.db'))), 1)

    def test_overwrite_updates_other_supported_settings(self):
        with closing(sqlite3.connect('data/liability.db')) as conn, conn:
            conn.executescript('''
                INSERT INTO birthday_channels VALUES (100,201);
                INSERT INTO user_tz VALUES (1,'UTC');
                INSERT INTO custom_responses VALUES (100,'hi','old');
                INSERT INTO custom_aliases VALUES (100,'hey','old');
                INSERT INTO phrase_responders VALUES (100,'hi','old',0);
            ''')
        cfg = {'birthdayChannel': legacy_map([['100','202']]),
               'userTimezones': legacy_map([['1','Europe/Rome']]),
               'customCommands': legacy_map([['100-hi','new']]),
               'aliases': legacy_map([['100-hey','ping']]),
               'autoResponders': legacy_map([['100',[{'trigger':'hi','response':'new','exact':True}]]])}
        self.export.write_text(json.dumps({'data': {'guild_configs': json.dumps(cfg)}}))
        self.assertEqual(self.run_import('--apply', '--bot-stopped', '--overwrite'), 0)
        with closing(sqlite3.connect('data/liability.db')) as conn:
            self.assertEqual(conn.execute('SELECT channel_id FROM birthday_channels').fetchone()[0], 202)
            self.assertEqual(conn.execute('SELECT zone FROM user_tz').fetchone()[0], 'Europe/Rome')
            self.assertEqual(conn.execute('SELECT response FROM custom_responses').fetchone()[0], 'new')
            self.assertEqual(conn.execute('SELECT target FROM custom_aliases').fetchone()[0], 'ping')
            self.assertEqual(conn.execute('SELECT response,exact FROM phrase_responders').fetchone(), ('new', 1))


class LegacyImportPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        source = {'economy': legacy_map([['1', 100]]), 'polls': legacy_map([['55', {'question': 'private text'}]])}
        payload = json.dumps({'data': {key: json.dumps(value) for key, value in source.items()}}).encode()
        attachment = SimpleNamespace(filename='backup.json', size=len(payload), read=AsyncMock(return_value=payload))
        self.author = SimpleNamespace(id=12, send=AsyncMock())
        self.ctx = SimpleNamespace(author=self.author, message=SimpleNamespace(attachments=[attachment], reference=None), send=AsyncMock())
        self.cog = OwnerExtras(SimpleNamespace(is_owner=AsyncMock(return_value=True)))

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_preview_is_private_and_partial_import_requires_confirmation(self):
        with patch('cogs.ownerextras.preview', return_value=Counter({'economy': 1})):
            await OwnerExtras.database_legacy.callback(self.cog, self.ctx)
        staged = next(Path('data/legacy-pending').glob('*.json'))
        private = str(self.author.send.await_args.kwargs['view'].to_components())
        self.assertIn('polls', private)
        self.assertNotIn('private text', private)
        await OwnerExtras.database_import_legacy.callback(self.cog, self.ctx, str(staged))
        self.assertIn('unsupported', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        with patch('cogs.ownerextras.schedule_maintenance', new=AsyncMock()) as schedule:
            await OwnerExtras.database_import_legacy.callback(self.cog, self.ctx, str(staged), 'partial')
            view = self.ctx.send.await_args.kwargs['view']
            confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Import')
            interaction = SimpleNamespace(user=self.author, response=SimpleNamespace(send_message=AsyncMock()))
            await confirm.callback(interaction)
            schedule.assert_awaited_once()
            self.assertTrue(schedule.await_args.args[2]['partial'])

    async def test_db_read_sqlite_confirms_partial_overwrite_from_attachment(self):
        with patch('cogs.ownerextras.preview', return_value=Counter({'economy': 1})):
            await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        private = str(self.author.send.await_args.kwargs['view'].to_components())
        self.assertIn('polls', private)
        self.assertNotIn('private text', private)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertEqual(view.timeout, 300)
        text = str(view.to_components())
        self.assertIn('overwritten', text)
        self.assertIn('unsupported', text)
        confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Partial Import')
        intruder = SimpleNamespace(user=SimpleNamespace(id=99), response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.ownerextras.schedule_maintenance', new=AsyncMock()) as schedule:
            await confirm.callback(intruder)
            schedule.assert_not_awaited()
            interaction = SimpleNamespace(user=self.author, response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                          followup=SimpleNamespace(send=AsyncMock()))
            await confirm.callback(interaction)
            request = schedule.await_args.args[2]
            self.assertTrue(schedule.await_args.kwargs['deferred'])
        self.assertTrue(request['partial'])
        self.assertTrue(request['overwrite'])
        self.assertEqual(self.author.send.await_count, 2)
        self.assertTrue(self.author.send.await_args.kwargs['file'].filename.startswith('pre-restore-'))
        command = maintenance_command(request)
        self.assertIn('--allow-partial', command)
        self.assertIn('--overwrite', command)

    async def test_db_read_sqlite_stops_if_safety_backup_fails(self):
        with patch('cogs.ownerextras.preview', return_value=Counter({'economy': 1})):
            await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Partial Import')
        interaction = SimpleNamespace(user=self.author, response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.ownerextras.backup_zip', side_effect=OSError('unavailable')), \
                patch('cogs.ownerextras.schedule_maintenance', new=AsyncMock()) as schedule:
            await confirm.callback(interaction)
        schedule.assert_not_awaited()
        self.assertIn('cancelled', interaction.followup.send.await_args.args[0])

    async def test_db_read_sqlite_stops_if_backup_cannot_be_sent(self):
        with patch('cogs.ownerextras.preview', return_value=Counter({'economy': 1})):
            await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        confirm = next(item for item in self.ctx.send.await_args.kwargs['view'].walk_children()
                       if getattr(item, 'label', None) == 'Confirm Partial Import')
        interaction = SimpleNamespace(user=self.author, response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        self.author.send.side_effect = discord.HTTPException(SimpleNamespace(status=403, reason='Forbidden'), 'DM blocked')
        with patch('cogs.ownerextras.schedule_maintenance', new=AsyncMock()) as schedule:
            await confirm.callback(interaction)
        schedule.assert_not_awaited()
        self.assertIn('cancelled', interaction.followup.send.await_args.args[0])

    async def test_db_read_sqlite_inspects_actual_database_schema(self):
        await db.conn.execute('''CREATE TABLE economy_accounts (user_id INTEGER PRIMARY KEY, wallet INTEGER DEFAULT 0,
            bank INTEGER DEFAULT 0, daily INTEGER DEFAULT 0, weekly INTEGER DEFAULT 0,
            monthly INTEGER DEFAULT 0, work INTEGER DEFAULT 0, crime INTEGER DEFAULT 0)''')
        await db.conn.commit()
        await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        preview = str(self.author.send.await_args.kwargs['view'].to_components())
        self.assertIn('economy', preview)
        self.assertIn('polls', preview)
        self.assertIn('Confirm Partial Import', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_db_read_sqlite_rejects_incompatible_columns_before_confirmation(self):
        await db.conn.execute('CREATE TABLE economy_accounts (user_id INTEGER PRIMARY KEY)')
        await db.conn.commit()
        await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        self.assertIn('missing tables or columns', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.author.send.assert_not_awaited()
        self.assertFalse(list(Path('data/legacy-pending').glob('*.json')))

    async def test_db_read_sqlite_accepts_replied_to_export(self):
        attachment = self.ctx.message.attachments[0]
        self.ctx.message.attachments = []
        self.ctx.message.reference = SimpleNamespace(resolved=SimpleNamespace(attachments=[attachment]))
        with patch('cogs.ownerextras.preview', return_value=Counter({'economy': 1})):
            await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        attachment.read.assert_awaited_once()
        self.assertIn('Confirm Partial Import', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_owner_status_is_checked_again_before_safety_backup(self):
        with patch('cogs.ownerextras.preview', return_value=Counter({'economy': 1})):
            await OwnerExtras.database_read_sqlite.callback(self.cog, self.ctx)
        self.cog.bot.is_owner.return_value = False
        confirm = next(item for item in self.ctx.send.await_args.kwargs['view'].walk_children()
                       if getattr(item, 'label', None) == 'Confirm Partial Import')
        interaction = SimpleNamespace(user=self.author, response=SimpleNamespace(send_message=AsyncMock()))
        with patch('cogs.ownerextras.backup_zip') as backup:
            await confirm.callback(interaction)
        backup.assert_not_called()
        self.assertEqual(self.author.send.await_count, 1)
