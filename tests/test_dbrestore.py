import os
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.ownerextras import OwnerExtras
from utils import db
from utils.dbrestore import current_database, extract_checked, restore_database


class DatabaseRestoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        await db.set_prefix(42, 'backup')
        self.backup_copy = Path('snapshot.tmp')
        with closing(sqlite3.connect('data/liability.db')) as source, closing(sqlite3.connect(self.backup_copy)) as dest:
            source.backup(dest)
        self.archive = Path('backup.zip')
        with zipfile.ZipFile(self.archive, 'w', zipfile.ZIP_DEFLATED) as output:
            output.write(self.backup_copy, 'liability.db')
        await db.set_prefix(42, 'current')

    async def asyncTearDown(self):
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_restore_requires_lock_and_saves_current_database(self):
        with self.assertRaises(BlockingIOError):
            db.acquire_use_lock(exclusive=True)
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        lock = db.acquire_use_lock(exclusive=True)
        try:
            safety = restore_database(self.archive, current_database(), lock)
        finally:
            os.close(lock)
        with closing(sqlite3.connect('data/liability.db')) as restored, closing(sqlite3.connect(safety)) as saved:
            self.assertEqual(restored.execute('SELECT prefix FROM guilds WHERE guild_id=42').fetchone()[0], 'backup')
            self.assertEqual(saved.execute('SELECT prefix FROM guilds WHERE guild_id=42').fetchone()[0], 'current')
        self.assertEqual(safety.stat().st_mode & 0o777, 0o600)

    async def test_schema_mismatch_is_blocked_before_replacement(self):
        with closing(sqlite3.connect(self.backup_copy)) as backup:
            backup.execute('CREATE TABLE unexpected (id INTEGER)')
            backup.commit()
        with zipfile.ZipFile(self.archive, 'w') as output:
            output.write(self.backup_copy, 'liability.db')
        with self.assertRaisesRegex(ValueError, 'schema differs'):
            extract_checked(self.archive, current_database())
        self.assertEqual(await db.get_prefix(42), 'current')

    async def test_active_wal_reader_blocks_restore_without_losing_changes(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        with closing(sqlite3.connect('data/liability.db', isolation_level=None)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT prefix FROM guilds WHERE guild_id=42').fetchone()
            with closing(sqlite3.connect('data/liability.db')) as writer:
                writer.execute("UPDATE guilds SET prefix='newest' WHERE guild_id=42")
                writer.commit()
            lock = db.acquire_use_lock(exclusive=True)
            try:
                with self.assertRaisesRegex(ValueError, 'journal files'):
                    restore_database(self.archive, current_database(), lock)
            finally:
                os.close(lock)
            with closing(sqlite3.connect('data/liability.db')) as check:
                self.assertEqual(check.execute('SELECT prefix FROM guilds WHERE guild_id=42').fetchone(), ('newest',))
            reader.execute('ROLLBACK')

    async def test_owner_can_stage_an_export_and_receives_private_instructions(self):
        payload = self.archive.read_bytes()
        attachment = SimpleNamespace(filename='backup.zip', size=len(payload), read=AsyncMock(return_value=payload))
        author = SimpleNamespace(id=1, send=AsyncMock())
        ctx = SimpleNamespace(author=author, send=AsyncMock(), message=SimpleNamespace(attachments=[attachment], reference=None))
        await OwnerExtras.database_read_sqlite.callback(OwnerExtras(None), ctx)
        instruction = str(author.send.await_args.kwargs['view'].to_components())
        self.assertIn('--bot-stopped --confirm-replace', instruction)
        staged = list(Path('data/restore-pending').glob('*.zip'))
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0].stat().st_mode & 0o777, 0o600)
        self.assertTrue(OwnerExtras.database_read_sqlite.checks)

    async def test_invalid_zip_is_removed_from_staging(self):
        attachment = SimpleNamespace(filename='bad.zip', size=3, read=AsyncMock(return_value=b'bad'))
        ctx = SimpleNamespace(author=SimpleNamespace(id=1, send=AsyncMock()), send=AsyncMock(),
                              message=SimpleNamespace(attachments=[attachment], reference=None))
        await OwnerExtras.database_read_sqlite.callback(OwnerExtras(None), ctx)
        self.assertFalse(list(Path('data/restore-pending').glob('*.zip')))
        ctx.author.send.assert_not_awaited()

    async def test_db_read_still_accepts_current_sqlite_zip(self):
        payload = self.archive.read_bytes()
        attachment = SimpleNamespace(filename='backup.zip', size=len(payload), read=AsyncMock(return_value=payload))
        author = SimpleNamespace(id=1, send=AsyncMock())
        ctx = SimpleNamespace(author=author, send=AsyncMock(), message=SimpleNamespace(attachments=[attachment], reference=None))
        await OwnerExtras.database_read.callback(OwnerExtras(None), ctx)
        self.assertIn('--bot-stopped --confirm-replace', str(author.send.await_args.kwargs['view'].to_components()))
        self.assertEqual(len(list(Path('data/restore-pending').glob('*.zip'))), 1)


if __name__ == '__main__':
    unittest.main()
