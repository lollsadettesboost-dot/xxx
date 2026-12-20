import asyncio
import getpass
import gzip
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from unittest.mock import AsyncMock, patch

import discord
import psycopg

from cogs.ownerextras import OwnerExtras
from utils import postgres_preferences, postgres_restore


def source_backup(data):
    return json.dumps({'exportedAt': '2026-01-01T00:00:00Z', 'keyCount': len(data), 'data': data}).encode()


class BackupFormatTests(unittest.TestCase):
    def test_source_values_are_preserved_in_json_and_gzip(self):
        data = {'guild_configs': '{"__type":"Map","entries":[["1",{"x":1}]]}',
                'unknown:key': '{ "value": "☃" }'}
        raw = source_backup(data)
        self.assertEqual(postgres_restore.parse_backup(raw), data)
        self.assertEqual(postgres_restore.parse_backup(gzip.compress(raw), compressed=True), data)
        snapshot, filename = postgres_restore.safety_backup(data)
        self.assertEqual(filename, 'pre-restore-postgresql.json')
        self.assertEqual(postgres_restore.parse_backup(snapshot), data)
        with patch('utils.postgres_restore.GZIP_THRESHOLD', 1):
            snapshot, filename = postgres_restore.safety_backup(data)
        self.assertTrue(filename.endswith('.json.gz'))
        self.assertEqual(postgres_restore.parse_backup(snapshot, compressed=True), data)

    def test_invalid_and_oversized_backups_are_rejected(self):
        invalid = [b'{', b'{"data":[]}', b'{"data":{"a":1}}', b'{"data":{"a":"x","a":"y"}}',
                   b'{"data":{"a":"\\u0000"}}', b'{"data":{"a":"\\ud800"}}']
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(postgres_restore.BackupError):
                postgres_restore.parse_backup(payload)
        with self.assertRaises(postgres_restore.BackupError):
            postgres_restore.parse_backup(b'not gzip', compressed=True)
        with patch('utils.postgres_restore.MAX_JSON', 10):
            with self.assertRaises(postgres_restore.BackupError):
                postgres_restore.parse_backup(gzip.compress(b'{"data":{"long":"value"}}'), compressed=True)

    def test_database_url_requires_postgresql_without_revealing_secrets(self):
        for value in ('', 'mysql://user:secret@host/db', 'not-a-url'):
            with self.subTest(value=value), patch.dict(os.environ, {'DATABASE_URL': value}):
                with self.assertRaises(postgres_restore.BackupError) as error:
                    postgres_restore.database_url()
                self.assertNotIn('secret', str(error.exception))
        with patch.dict(os.environ, {'DATABASE_URL': 'postgresql://user:secret@localhost/db'}):
            self.assertEqual(postgres_restore.database_url(), 'postgresql://user:secret@localhost/db')


class PostgresReadCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = {'guild_configs': '{"old":true}', 'unknown:key': '[1,2]'}
        raw = source_backup(self.data)
        self.attachment = SimpleNamespace(filename='backup.json', size=len(raw), read=AsyncMock(return_value=raw))
        self.author = SimpleNamespace(id=123, send=AsyncMock())
        self.ctx = SimpleNamespace(author=self.author, message=SimpleNamespace(attachments=[self.attachment], reference=None),
                                   send=AsyncMock())
        self.bot = SimpleNamespace(is_owner=AsyncMock(return_value=True), close=AsyncMock())
        self.cog = OwnerExtras(self.bot)
        self.url = 'postgresql://user:secret@localhost/db'

    def interaction(self, user=None):
        return SimpleNamespace(user=user or self.author,
                               response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                               followup=SimpleNamespace(send=AsyncMock()))

    async def prepare(self):
        with patch.dict(os.environ, {'DATABASE_URL': self.url}):
            await OwnerExtras.database_read.callback(self.cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        button = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Restore')
        return view, button

    async def test_json_goes_to_postgresql_only_after_owner_confirms(self):
        view, button = await self.prepare()
        self.assertEqual(view.timeout, 300)
        description = str(view.to_components())
        self.assertIn('PostgreSQL', description)
        self.assertIn('SQLite', description)
        self.assertNotIn('secret', description)
        self.assertNotIn('unknown:key', description)
        outsider = self.interaction(SimpleNamespace(id=999))
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock(return_value=postgres_restore.RestoreResult(2, False))) as restore:
            await button.callback(outsider)
            restore.assert_not_awaited()
            owner = self.interaction()
            await button.callback(owner)
            restore.assert_awaited_once()
            self.assertEqual(restore.await_args.args[:2], (self.url, self.data))
            self.assertIn('Restored **2**', owner.followup.send.await_args.args[0])
            self.assertTrue(self.bot.restart_requested)
            self.bot.close.assert_awaited_once()
            again = self.interaction()
            await button.callback(again)
            self.assertIn('already used', again.response.send_message.await_args.args[0])
            restore.assert_awaited_once()

    async def test_missing_postgresql_configuration_does_not_fall_back_to_sqlite(self):
        with patch.dict(os.environ, {'DATABASE_URL': ''}):
            await OwnerExtras.database_read.callback(self.cog, self.ctx)
        self.attachment.read.assert_not_awaited()
        self.assertIn('DATABASE_URL', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_reply_attachment_is_accepted(self):
        self.ctx.message.attachments = []
        self.ctx.message.reference = SimpleNamespace(resolved=SimpleNamespace(attachments=[self.attachment]))
        view, _ = await self.prepare()
        self.assertIn('Confirm Restore', str(view.to_components()))
        self.attachment.read.assert_awaited_once()

    async def test_owner_permission_is_checked_again_at_confirmation(self):
        _, button = await self.prepare()
        self.bot.is_owner.return_value = False
        interaction = self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock()) as restore:
            await button.callback(interaction)
        restore.assert_not_awaited()
        self.assertIn('Only the bot owner', interaction.response.send_message.await_args.args[0])

    async def test_no_backup_or_connection_details_are_disclosed_on_failure(self):
        _, button = await self.prepare()
        interaction = self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock(side_effect=psycopg.OperationalError('secret'))):
            await button.callback(interaction)
        self.assertIn('PostgreSQL restore failed', interaction.followup.send.await_args.args[0])
        self.assertNotIn('secret', interaction.followup.send.await_args.args[0])

    async def test_connection_timeout_is_not_reported_as_a_dm_failure(self):
        _, button = await self.prepare()
        interaction = self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock(side_effect=asyncio.TimeoutError())):
            await button.callback(interaction)
        self.assertIn('PostgreSQL restore failed', interaction.followup.send.await_args.args[0])

    async def test_uncertain_commit_warns_before_retry(self):
        _, button = await self.prepare()
        interaction = self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock(side_effect=postgres_restore.CommitUncertain())):
            await button.callback(interaction)
        self.assertIn('before retrying', interaction.followup.send.await_args.args[0])

    async def test_failed_safety_dm_reports_no_committed_restore(self):
        _, button = await self.prepare()
        interaction = self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock(side_effect=postgres_restore.BackupDeliveryError())):
            await button.callback(interaction)
        self.assertIn('No restore was committed', interaction.followup.send.await_args.args[0])

    async def test_simultaneous_confirmations_only_start_one_restore(self):
        _, button = await self.prepare()
        started, release = asyncio.Event(), asyncio.Event()
        async def slow_owner_check(user):
            started.set()
            await release.wait()
            return True
        self.bot.is_owner.side_effect = slow_owner_check
        first, second = self.interaction(), self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore', new=AsyncMock(return_value=postgres_restore.RestoreResult(2, False))) as restore:
            task = asyncio.create_task(button.callback(first))
            await started.wait()
            await button.callback(second)
            release.set()
            await task
            self.assertIn('already used', second.response.send_message.await_args.args[0])
            restore.assert_awaited_once()

    async def test_owner_is_told_when_existing_table_was_preserved(self):
        _, button = await self.prepare()
        interaction = self.interaction()
        with patch('cogs.ownerextras.postgres_restore.restore',
                   new=AsyncMock(return_value=postgres_restore.RestoreResult(2, True))):
            await button.callback(interaction)
        self.assertIn('existing rows were not imported', interaction.followup.send.await_args.args[0])
        self.bot.close.assert_awaited_once()


class CommitOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_loss_during_commit_is_reported_as_uncertain(self):
        class Cursor:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def execute(self, *args):
                pass
            async def executemany(self, *args):
                pass
            def __aiter__(self):
                return self
            async def __anext__(self):
                raise StopAsyncIteration
        class Transaction:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                raise psycopg.OperationalError('connection lost')
        connection = SimpleNamespace(execute=AsyncMock(), close=AsyncMock(),
                                     transaction=lambda: Transaction(), cursor=lambda **kwargs: Cursor())
        with patch('utils.postgres_restore.psycopg.AsyncConnection.connect', new=AsyncMock(return_value=connection)), \
                patch('utils.postgres_restore.prepare_table', new=AsyncMock(return_value=('bot_kv', False))):
            with self.assertRaises(postgres_restore.CommitUncertain):
                await postgres_restore.restore('postgresql://localhost/db', {'a': 'b'}, AsyncMock())
        connection.close.assert_awaited_once()


def postgres_bin():
    initdb = shutil.which('initdb')
    if initdb:
        return str(Path(initdb).parent)
    for directory in sorted(Path('/usr/lib/postgresql').glob('*/bin'), reverse=True):
        if (directory / 'initdb').is_file() and (directory / 'pg_ctl').is_file():
            return str(directory)
    return None


PG_BIN = postgres_bin()


@unittest.skipUnless(PG_BIN and os.geteuid() != 0, 'PostgreSQL server binaries and a non-root user are required')
class PostgreSQLIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix='liability-pg-test-')
        cls.root = Path(cls.directory.name)
        cls.data = cls.root / 'data'
        cls.socket = cls.root / 'socket'
        cls.socket.mkdir()
        try:
            subprocess.run([str(Path(PG_BIN) / 'initdb'), '-D', str(cls.data), '--no-locale', '--encoding=UTF8',
                            '--auth-local=trust', '--auth-host=trust'], check=True, capture_output=True, timeout=60)
            options = f"-F -c listen_addresses='' -k {cls.socket} -p 55432"
            subprocess.run([str(Path(PG_BIN) / 'pg_ctl'), '-D', str(cls.data), '-l', str(cls.root / 'postgres.log'),
                            '-o', options, '-w', 'start'], check=True, capture_output=True, timeout=60)
        except BaseException:
            cls.directory.cleanup()
            raise
        cls.url = f'postgresql://{quote(getpass.getuser())}@localhost/postgres?host={quote(str(cls.socket), safe="")}&port=55432'

    @classmethod
    def tearDownClass(cls):
        try:
            subprocess.run([str(Path(PG_BIN) / 'pg_ctl'), '-D', str(cls.data), '-m', 'fast', '-w', 'stop'],
                           check=True, capture_output=True, timeout=60)
        finally:
            cls.directory.cleanup()

    async def asyncSetUp(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('DROP TABLE IF EXISTS liability_db_read_kv')
            await conn.execute('DROP TABLE IF EXISTS bot_kv')
            await conn.execute('CREATE TABLE bot_kv ("key" TEXT PRIMARY KEY, "value" TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT NOW())')
            await conn.execute('INSERT INTO bot_kv ("key", "value") VALUES (%s,%s),(%s,%s)',
                               ('existing', 'old', 'unrelated', 'keep'))

    async def rows(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            cursor = await conn.execute('SELECT "key", "value" FROM bot_kv ORDER BY "key"')
            return dict(await cursor.fetchall())

    async def test_real_restore_backups_and_preserves_all_unknown_keys(self):
        snapshot = []
        async def deliver(data, filename):
            snapshot.append((postgres_restore.parse_backup(data, compressed=filename.endswith('.gz')), filename))
        special_key = "x'); DROP TABLE bot_kv; --"
        entries = {'existing': '{"changed":true}', 'unrecognized:key': '{ "untouched": [1,2] }', special_key: '"safe"'}
        count = await postgres_restore.restore(self.url, entries, deliver)
        self.assertEqual(count, postgres_restore.RestoreResult(3, False))
        self.assertEqual(snapshot[0][0], {'existing': 'old', 'unrelated': 'keep'})
        self.assertEqual(await self.rows(), {'existing': '{"changed":true}', 'unrecognized:key': '{ "untouched": [1,2] }',
                                             special_key: '"safe"', 'unrelated': 'keep'})

    async def test_discord_confirmation_restores_real_postgresql_and_sends_snapshot(self):
        data = {'existing': '{"source":true}', 'extra': '[1,2]'}
        payload = source_backup(data)
        attachment = SimpleNamespace(filename='source.json', size=len(payload), read=AsyncMock(return_value=payload))
        author = SimpleNamespace(id=12, send=AsyncMock())
        ctx = SimpleNamespace(author=author, message=SimpleNamespace(attachments=[attachment], reference=None), send=AsyncMock())
        cog = OwnerExtras(SimpleNamespace(is_owner=AsyncMock(return_value=True), close=AsyncMock()))
        with patch.dict(os.environ, {'DATABASE_URL': self.url}):
            await OwnerExtras.database_read.callback(cog, ctx)
        button = next(item for item in ctx.send.await_args.kwargs['view'].walk_children()
                      if getattr(item, 'label', None) == 'Confirm Restore')
        interaction = SimpleNamespace(user=author, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        await button.callback(interaction)
        author.send.assert_awaited_once()
        backup = author.send.await_args.kwargs['file']
        self.assertEqual(postgres_restore.parse_backup(backup.fp.read()), {'existing': 'old', 'unrelated': 'keep'})
        backup.close()
        self.assertEqual(await self.rows(), {'existing': '{"source":true}', 'extra': '[1,2]', 'unrelated': 'keep'})
        self.assertIn('Restored **2**', interaction.followup.send.await_args.args[0])

    async def test_failed_safety_delivery_never_changes_database(self):
        async def fail(data, filename):
            raise discord.HTTPException(SimpleNamespace(status=403, reason='Forbidden'), 'DM blocked')
        with self.assertRaises(postgres_restore.BackupDeliveryError):
            await postgres_restore.restore(self.url, {'existing': 'new'}, fail)
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})

    async def test_safety_delivery_timeout_never_changes_database(self):
        async def slow(data, filename):
            await asyncio.sleep(1)
        with patch('utils.postgres_restore.SEND_TIMEOUT', 0.01):
            with self.assertRaises(postgres_restore.BackupDeliveryError):
                await postgres_restore.restore(self.url, {'existing': 'new'}, slow)
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})

    async def test_oversized_safety_backup_never_changes_database(self):
        deliver = AsyncMock()
        with patch('utils.postgres_restore.MAX_ARCHIVE', 10):
            with self.assertRaises(postgres_restore.BackupError):
                await postgres_restore.restore(self.url, {'existing': 'new'}, deliver)
        deliver.assert_not_awaited()
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})

    async def test_failed_write_rolls_back_all_keys(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('ALTER TABLE bot_kv ADD CONSTRAINT deny_key CHECK ("key" <> \'blocked\')')
        deliver = AsyncMock()
        with self.assertRaises(psycopg.errors.CheckViolation):
            await postgres_restore.restore(self.url, {'existing': 'new', 'blocked': 'fail'}, deliver)
        deliver.assert_awaited_once()
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})

    async def test_snapshot_lock_blocks_concurrent_writers(self):
        blocked = []
        async def deliver(data, filename):
            async with await psycopg.AsyncConnection.connect(self.url) as other:
                await other.execute("SET LOCAL lock_timeout = '100ms'")
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    await other.execute('UPDATE bot_kv SET "value"=%s WHERE "key"=%s', ('race', 'existing'))
                blocked.append(True)
        await postgres_restore.restore(self.url, {'existing': 'new'}, deliver)
        self.assertEqual(blocked, [True])
        self.assertEqual((await self.rows())['existing'], 'new')

    async def test_missing_table_is_created_and_restored_after_backup(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('DROP TABLE bot_kv')
        deliver = AsyncMock()
        result = await postgres_restore.restore(self.url, {'x': 'y'}, deliver)
        self.assertEqual(result, postgres_restore.RestoreResult(1, False))
        deliver.assert_awaited_once()
        self.assertEqual(postgres_restore.parse_backup(deliver.await_args.args[0]), {})
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            cursor = await conn.execute('SELECT "key", "value" FROM bot_kv')
            self.assertEqual(await cursor.fetchall(), [('x', 'y')])

    async def test_incompatible_table_is_preserved_and_preferences_use_separate_store(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('ALTER TABLE bot_kv DROP COLUMN updated_at')
        deliver = AsyncMock()
        result = await postgres_restore.restore(self.url, {'music_247': '{"__type":"Map","entries":[["1","2"]]}'}, deliver)
        self.assertEqual(result, postgres_restore.RestoreResult(1, True))
        deliver.assert_awaited_once()
        self.assertEqual(postgres_restore.parse_backup(deliver.await_args.args[0]), {})
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})
        rows, _ = await postgres_preferences.fetch_source(self.url)
        self.assertIn('music_247', rows)
        self.assertEqual(rows['music_247'][0], '{"__type":"Map","entries":[["1","2"]]}')
        await postgres_restore.restore(self.url, {'another': '"value"'}, deliver)
        self.assertIn('music_247', postgres_restore.parse_backup(deliver.await_args.args[0]))

    async def test_new_table_is_rolled_back_if_safety_delivery_fails(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('DROP TABLE bot_kv')
        with self.assertRaises(postgres_restore.BackupDeliveryError):
            await postgres_restore.restore(self.url, {'x': 'y'}, AsyncMock(side_effect=RuntimeError('DM failed')))
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            cursor = await conn.execute("SELECT to_regclass('bot_kv')")
            self.assertIsNone((await cursor.fetchone())[0])

    async def test_separate_table_is_rolled_back_if_safety_delivery_fails(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('ALTER TABLE bot_kv DROP COLUMN updated_at')
        with self.assertRaises(postgres_restore.BackupDeliveryError):
            await postgres_restore.restore(self.url, {'x': 'y'}, AsyncMock(side_effect=RuntimeError('DM failed')))
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            cursor = await conn.execute("SELECT to_regclass('liability_db_read_kv')")
            self.assertIsNone((await cursor.fetchone())[0])

    async def test_unrelated_separate_table_is_never_overwritten(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('ALTER TABLE bot_kv DROP COLUMN updated_at')
            await conn.execute('CREATE TABLE liability_db_read_kv (private TEXT)')
            await conn.execute("INSERT INTO liability_db_read_kv VALUES ('keep')")
        deliver = AsyncMock()
        with self.assertRaises(postgres_restore.BackupError):
            await postgres_restore.restore(self.url, {'x': 'y'}, deliver)
        deliver.assert_not_awaited()
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            cursor = await conn.execute('SELECT private FROM liability_db_read_kv')
            self.assertEqual(await cursor.fetchall(), [('keep',)])

    async def test_different_existing_table_layout_is_preserved(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('DROP TABLE bot_kv')
            await conn.execute('CREATE TABLE bot_kv (id INTEGER PRIMARY KEY, note TEXT)')
            await conn.execute("INSERT INTO bot_kv VALUES (1, 'keep')")
        result = await postgres_restore.restore(self.url, {'music_247': '{}'}, AsyncMock())
        self.assertTrue(result.separate)
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            cursor = await conn.execute('SELECT id, note FROM bot_kv')
            self.assertEqual(await cursor.fetchall(), [(1, 'keep')])
        rows, _ = await postgres_preferences.fetch_source(self.url)
        self.assertEqual(rows['music_247'][0], '{}')

    async def test_missing_unique_constraint_uses_separate_table(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('ALTER TABLE bot_kv DROP CONSTRAINT bot_kv_pkey')
        result = await postgres_restore.restore(self.url, {'x': 'y'}, AsyncMock())
        self.assertTrue(result.separate)
        self.assertEqual(await self.rows(), {'existing': 'old', 'unrelated': 'keep'})

    async def test_concurrent_first_imports_serialize_table_creation(self):
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            await conn.execute('DROP TABLE bot_kv')
        started, release = asyncio.Event(), asyncio.Event()
        async def slow_delivery(data, filename):
            started.set()
            await release.wait()
        second_delivery = AsyncMock()
        first = asyncio.create_task(postgres_restore.restore(self.url, {'a': '1'}, slow_delivery))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            second = asyncio.create_task(postgres_restore.restore(self.url, {'b': '2'}, second_delivery))
            await asyncio.sleep(0.05)
            self.assertFalse(second.done())
            release.set()
            await asyncio.gather(first, second)
        finally:
            release.set()
            await asyncio.gather(first, return_exceptions=True)
        self.assertEqual(await self.rows(), {'a': '1', 'b': '2'})
        self.assertEqual(postgres_restore.parse_backup(second_delivery.await_args.args[0]), {'a': '1'})
