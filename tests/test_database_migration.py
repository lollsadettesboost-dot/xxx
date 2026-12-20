import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tools.migrate_database import migrate
from utils import db


class DatabaseMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous_cwd = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        os.mkdir('data')
        self.addAsyncCleanup(self.cleanup)

    async def cleanup(self):
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous_cwd)
        self.directory.cleanup()

    def make_database(self, path, value='!'):
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(db.SCHEMA)
            conn.execute('INSERT INTO guilds VALUES (42, ?)', (value,))

    async def test_migration_preserves_tables_and_prefix(self):
        self.make_database('data/previous.db')
        migrate(Path('data/previous.db'))
        self.assertFalse(Path('data/previous.db').exists())
        await db.init()
        self.assertEqual(await db.get_prefix(42), '!')
        self.assertEqual(db.DB_PATH, db.DEFAULT_DB_PATH)

    async def test_offline_maintenance_and_bot_use_are_mutually_exclusive(self):
        await db.init()
        with self.assertRaises(BlockingIOError):
            db.acquire_use_lock(exclusive=True)
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        exclusive = db.acquire_use_lock(exclusive=True)
        try:
            with self.assertRaises(BlockingIOError):
                await db.init()
        finally:
            os.close(exclusive)
        await db.init()

    async def test_two_bot_databases_block_startup(self):
        self.make_database('data/previous.db', '!')
        self.make_database('data/liability.db', '?')
        with self.assertRaisesRegex(RuntimeError, 'Multiple bot databases'):
            await db.init()
        with self.assertRaises(FileExistsError):
            migrate(Path('data/previous.db'))
        with closing(sqlite3.connect('data/previous.db')) as first, closing(sqlite3.connect('data/liability.db')) as second:
            self.assertEqual(first.execute('SELECT prefix FROM guilds').fetchone()[0], '!')
            self.assertEqual(second.execute('SELECT prefix FROM guilds').fetchone()[0], '?')

    async def test_stopped_wal_database_migrates_committed_rows(self):
        self.make_database('data/previous.db')
        with closing(sqlite3.connect('data/previous.db')) as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute("UPDATE guilds SET prefix = '?' WHERE guild_id = 42")
            conn.commit()
        migrate(Path('data/previous.db'))
        await db.init()
        self.assertEqual(await db.get_prefix(42), '?')
        self.assertFalse(Path('data/previous.db').exists())

    async def test_active_wal_keeps_source_and_prevents_migration(self):
        self.make_database('data/previous.db')
        with closing(sqlite3.connect('data/previous.db')) as active:
            active.execute('PRAGMA journal_mode=WAL')
            active.execute("UPDATE guilds SET prefix = '?' WHERE guild_id = 42")
            active.commit()
            with self.assertRaisesRegex(RuntimeError, 'journal files'):
                migrate(Path('data/previous.db'))
            self.assertTrue(Path('data/previous.db').exists())
            self.assertFalse(Path('data/liability.db').exists())
            self.assertEqual(active.execute('SELECT prefix FROM guilds').fetchone()[0], '?')

    async def test_active_rollback_journal_preserves_source(self):
        self.make_database('data/previous.db')
        with closing(sqlite3.connect('data/previous.db')) as active:
            active.execute('BEGIN IMMEDIATE')
            active.execute("UPDATE guilds SET prefix = '?' WHERE guild_id = 42")
            with self.assertRaisesRegex(RuntimeError, 'journal files'):
                migrate(Path('data/previous.db'))
            self.assertTrue(Path('data/previous.db').exists())
            self.assertFalse(Path('data/liability.db').exists())
            active.rollback()

    async def test_refuses_unrelated_database(self):
        with closing(sqlite3.connect('data/other.db')) as conn, conn:
            conn.execute('CREATE TABLE other (id INTEGER)')
        with self.assertRaisesRegex(ValueError, 'not a recognised bot database'):
            migrate(Path('data/other.db'))
        self.assertTrue(Path('data/other.db').exists())
        self.assertFalse(Path('data/liability.db').exists())

    async def test_cli_migrates_when_all_instances_are_stopped(self):
        self.make_database('data/previous.db')
        script = Path(__file__).resolve().parent.parent / 'tools/migrate_database.py'
        result = subprocess.run([sys.executable, str(script), 'data/previous.db', '--bot-stopped'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(Path('data/previous.db').exists())
        await db.init()
        self.assertEqual(await db.get_prefix(42), '!')

    async def test_cli_requires_stopped_confirmation(self):
        self.make_database('data/previous.db')
        script = Path(__file__).resolve().parent.parent / 'tools/migrate_database.py'
        result = subprocess.run([sys.executable, str(script), 'data/previous.db'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('stop every bot instance', result.stderr)
        self.assertTrue(Path('data/previous.db').exists())
        self.assertFalse(Path('data/liability.db').exists())


if __name__ == '__main__':
    unittest.main()
