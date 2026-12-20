import fcntl
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from utils.import_errors import IMPORT_FAILURE_CODES
from utils.maintenance import deliver_results, execute_maintenance
from tools.import_legacy import failure_reason


REPO = Path(__file__).resolve().parent.parent


class LegacySubprocessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        for name in ('tools/import_legacy.py', 'utils/db.py', 'utils/dbrestore.py', 'utils/import_errors.py'):
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, dest)
        (self.root / 'volume/data/legacy-pending').mkdir(parents=True)
        (self.root / 'data').symlink_to(self.root / 'volume/data', target_is_directory=True)
        os.chdir(self.root)
        with closing(sqlite3.connect('data/liability.db')) as connection, connection:
            connection.executescript('''
                CREATE TABLE guilds (guild_id INTEGER PRIMARY KEY, prefix TEXT);
                CREATE TABLE user_prefixes (user_id INTEGER PRIMARY KEY, prefix TEXT);
                CREATE TABLE premium (guild_id INTEGER PRIMARY KEY, expires INTEGER);
                CREATE TABLE economy_accounts (user_id INTEGER PRIMARY KEY, wallet INTEGER DEFAULT 0,
                    bank INTEGER DEFAULT 0, daily INTEGER DEFAULT 0, weekly INTEGER DEFAULT 0,
                    monthly INTEGER DEFAULT 0, work INTEGER DEFAULT 0, crime INTEGER DEFAULT 0);
                INSERT INTO economy_accounts(user_id,wallet) VALUES (1,999);
            ''')
        economy = {'__type': 'Map', 'entries': [['1', 100]]}
        self.export = Path('data/legacy-pending/export.json')
        self.export.write_text(json.dumps({'data': {'economy': json.dumps(economy)}}))
        self.request = {'kind': 'legacy', 'backup': str(self.export), 'user_id': 12,
                        'partial': False, 'overwrite': True}
        self.user = SimpleNamespace(id=12, send=AsyncMock())
        self.bot = SimpleNamespace(get_user=lambda _: self.user, is_owner=AsyncMock(return_value=True))

    async def asyncTearDown(self):
        os.chdir(self.previous)
        self.directory.cleanup()

    def balance(self):
        with closing(sqlite3.connect('data/liability.db')) as connection:
            return connection.execute('SELECT wallet FROM economy_accounts WHERE user_id=1').fetchone()[0]

    def receipt(self):
        return json.loads(Path('data/.maintenance-result-12.json').read_text())

    async def test_real_subprocess_respects_lock_and_succeeds_on_volume(self):
        fd = os.open('data/.database-use.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            self.assertFalse(execute_maintenance(self.request))
            self.assertEqual(self.receipt()['failure'], 'database_busy')
            self.assertEqual(self.balance(), 999)
            await deliver_results(self.bot)
            self.assertIn('database is in use', self.user.send.await_args.args[0])
        finally:
            os.close(fd)
        self.assertTrue(execute_maintenance(self.request))
        self.assertEqual(self.balance(), 100)
        self.assertTrue(self.receipt()['succeeded'])
        self.assertEqual(len(list(Path('data/restore-safety').glob('*.db'))), 1)

    async def test_real_subprocess_reports_invalid_file_without_disclosing_contents(self):
        self.export.write_text('private-fixture-not-json')
        self.assertFalse(execute_maintenance(self.request))
        self.assertEqual(self.receipt()['failure'], 'invalid_export')
        self.assertEqual(self.balance(), 999)
        await deliver_results(self.bot)
        text = self.user.send.await_args.args[0]
        self.assertIn('invalid', text)
        self.assertNotIn('private-fixture', text)
        self.assertFalse(Path('data/restore-safety').exists())

    async def test_real_subprocess_rejects_schema_before_writing(self):
        with closing(sqlite3.connect('data/liability.db')) as connection, connection:
            connection.execute('DROP TABLE economy_accounts')
            connection.execute('CREATE TABLE economy_accounts (user_id INTEGER PRIMARY KEY)')
        self.assertFalse(execute_maintenance(self.request))
        self.assertEqual(self.receipt()['failure'], 'database_schema')
        self.assertFalse(Path('data/restore-safety').exists())
        await deliver_results(self.bot)
        self.assertIn('schema', self.user.send.await_args.args[0])

    async def test_real_subprocess_rolls_back_and_reports_write_failure(self):
        with closing(sqlite3.connect('data/liability.db')) as connection, connection:
            connection.execute("CREATE TRIGGER reject_wallet BEFORE UPDATE ON economy_accounts BEGIN SELECT RAISE(ABORT, 'private-fixture'); END")
        self.assertFalse(execute_maintenance(self.request))
        self.assertEqual(self.receipt()['failure'], 'write_failed')
        self.assertEqual(self.balance(), 999)
        await deliver_results(self.bot)
        text = self.user.send.await_args.args[0]
        self.assertIn('safety backup', text)
        self.assertNotIn('private-fixture', text)
        self.assertEqual(len(list(Path('data/restore-safety').glob('*.db'))), 1)

    async def test_unknown_failure_does_not_claim_another_instance(self):
        with patch('utils.maintenance.subprocess.run', return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(execute_maintenance(self.request))
        self.assertIsNone(self.receipt()['failure'])
        await deliver_results(self.bot)
        text = self.user.send.await_args.args[0]
        self.assertIn('logs', text)
        self.assertNotIn('another bot', text)

    async def test_missing_staged_file_is_reported(self):
        self.export.unlink()
        self.assertFalse(execute_maintenance(self.request))
        self.assertEqual(self.receipt()['failure'], 'export_unavailable')
        await deliver_results(self.bot)
        self.assertIn('Attach the backup', self.user.send.await_args.args[0])

    async def test_failed_backup_is_reported_without_claiming_database_lock(self):
        with patch('utils.maintenance.subprocess.run', return_value=SimpleNamespace(returncode=IMPORT_FAILURE_CODES['safety_backup'])):
            self.assertFalse(execute_maintenance(self.request))
        await deliver_results(self.bot)
        text = self.user.send.await_args.args[0]
        self.assertIn('storage and permissions', text)
        self.assertNotIn('another bot', text)

    async def test_specific_failure_codes_are_distinct(self):
        self.assertEqual(len(set(IMPORT_FAILURE_CODES.values())), len(IMPORT_FAILURE_CODES))
        self.assertEqual(failure_reason('lock', BlockingIOError()), 'database_busy')
        self.assertEqual(failure_reason('backup', BlockingIOError()), 'safety_backup')
