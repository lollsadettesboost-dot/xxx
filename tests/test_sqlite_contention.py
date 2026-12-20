import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from cogs.economy import Economy
from cogs.notify import Notify
from cogs.premiumcredits import PremiumCredits
from cogs.serverstats import ServerStats
from cogs.temporaryresources import TemporaryResources
from cogs.ticketpanels import TicketPanels
from utils import db


class TransactionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_commit_rolls_back_and_connection_can_be_reused(self):
        for factory in (Economy, lambda: Notify(None), lambda: TicketPanels(None), PremiumCredits):
            with self.subTest(cog=factory), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'test.db'
                with closing(sqlite3.connect(path)) as setup:
                    setup.execute('CREATE TABLE changes (value TEXT)')
                    setup.commit()
                async with aiosqlite.connect(path) as writer:
                    await writer.execute('PRAGMA busy_timeout=30')
                    cog = factory()
                    cog.conn = writer
                    with closing(sqlite3.connect(path, isolation_level=None)) as reader:
                        reader.execute('BEGIN')
                        reader.execute('SELECT * FROM changes').fetchall()
                        with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                            async with cog.transaction():
                                await writer.execute("INSERT INTO changes VALUES ('failed')")
                        self.assertFalse(writer.in_transaction)
                        reader.execute('ROLLBACK')
                    async with cog.transaction():
                        await writer.execute("INSERT INTO changes VALUES ('saved')")
                    async with writer.execute('SELECT value FROM changes') as cursor:
                        self.assertEqual(await cursor.fetchall(), [('saved',)])


class ConcurrentDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()

    async def asyncTearDown(self):
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_active_reader_does_not_block_economy_commit(self):
        cog = Economy()
        await cog.cog_load()
        await cog.conn.execute('PRAGMA busy_timeout=30')
        try:
            for connection in (db.conn, cog.conn):
                async with connection.execute('PRAGMA synchronous') as cursor:
                    self.assertEqual(await cursor.fetchone(), (2,))
            with closing(sqlite3.connect(db.DB_PATH, isolation_level=None)) as reader:
                reader.execute('BEGIN')
                reader.execute('SELECT * FROM economy_accounts').fetchall()
                async with cog.transaction():
                    await cog.conn.execute('INSERT INTO economy_accounts (user_id,wallet) VALUES (?,?)', (1, 10))
                reader.execute('ROLLBACK')
            async with cog.conn.execute('SELECT wallet FROM economy_accounts WHERE user_id=1') as cursor:
                self.assertEqual(await cursor.fetchone(), (10,))
        finally:
            await cog.cog_unload()

    async def test_shared_read_snapshot_does_not_poison_later_writes(self):
        await db.execute('CREATE TABLE shared_snapshot (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)')
        await db.execute('INSERT INTO shared_snapshot VALUES (1,0),(2,0),(3,0)')
        cursor = await db.conn.execute('SELECT id,n FROM shared_snapshot ORDER BY id')
        try:
            self.assertEqual(await cursor.fetchone(), (1, 0))
            with closing(sqlite3.connect(db.DB_PATH)) as external:
                external.execute('UPDATE shared_snapshot SET n=1 WHERE id=2')
                external.commit()
            await asyncio.wait_for(db.execute('UPDATE shared_snapshot SET n=n+1 WHERE id=1'), timeout=2)
        finally:
            await cursor.close()
            if db.conn.in_transaction:
                await db.conn.rollback()
        await db.execute('UPDATE shared_snapshot SET n=n+1 WHERE id=1')
        self.assertEqual(await db.fetchone('SELECT n FROM shared_snapshot WHERE id=1'), (2,))

    async def test_locked_stats_batch_is_retried_without_losing_counts(self):
        cog = ServerStats(SimpleNamespace())
        await cog.cog_load()
        cog.flush.cancel()
        task = cog.flush.get_task()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await getattr(cog, 'conn', db.conn).execute('PRAGMA busy_timeout=30')
        key = (1, '2026-12-20', 2, 3)
        cog.buf[key] = 4
        try:
            with closing(sqlite3.connect(db.DB_PATH, isolation_level=None)) as blocker:
                blocker.execute('BEGIN IMMEDIATE')
                await cog.flush()
                self.assertEqual(cog.buf[key], 4)
                blocker.execute('ROLLBACK')
            await cog.flush()
            self.assertEqual(await db.fetchone('SELECT n FROM st_msg WHERE guild_id=?', 1), (4,))
            await cog.flush()
            self.assertEqual(await db.fetchone('SELECT n FROM st_msg WHERE guild_id=?', 1), (4,))
        finally:
            await cog.cog_unload()

    async def test_cancel_during_stats_commit_does_not_duplicate_the_batch(self):
        cog = ServerStats(SimpleNamespace())
        await cog.cog_load()
        cog.flush.cancel()
        task = cog.flush.get_task()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        key = (1, '2026-12-20', 2, 3)
        cog.buf[key] = 4
        started, release = asyncio.Event(), asyncio.Event()
        commit = cog.conn.commit
        async def slow_commit():
            started.set()
            await release.wait()
            await commit()
        try:
            with patch.object(cog.conn, 'commit', side_effect=slow_commit):
                flush = asyncio.create_task(cog.flush())
                await started.wait()
                flush.cancel()
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await flush
            self.assertFalse(cog.buf)
            await cog.flush()
            self.assertEqual(await db.fetchone('SELECT n FROM st_msg WHERE guild_id=?', 1), (4,))
        finally:
            release.set()
            await cog.cog_unload()

    async def test_parallel_message_writers_and_stats_preserve_counts(self):
        economy, stats = Economy(), ServerStats(SimpleNamespace())
        await economy.cog_load()
        await stats.cog_load()
        stats.flush.cancel()
        task = stats.flush.get_task()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await db.execute('CREATE TABLE activity (id INTEGER PRIMARY KEY, n INTEGER NOT NULL)')
        await db.execute('INSERT INTO activity VALUES (1, 0)')
        guild = SimpleNamespace(id=1)
        author = SimpleNamespace(id=2, bot=False)
        channel = SimpleNamespace(id=3)
        messages = [SimpleNamespace(id=index, guild=guild, author=author, channel=channel) for index in range(30)]
        try:
            await asyncio.gather(*(operation for message in messages for operation in (
                economy.on_message(message), stats.on_message(message), db.execute('UPDATE activity SET n=n+1 WHERE id=1'))))
            await stats.flush()
            self.assertEqual(await db.fetchone('SELECT n FROM activity WHERE id=1'), (30,))
            self.assertEqual((await db.fetchone('SELECT SUM(n) FROM st_msg'))[0], 30)
            async with economy.conn.execute('SELECT messages FROM economy_objectives WHERE user_id=2') as cursor:
                self.assertEqual(await cursor.fetchone(), (5,))
        finally:
            await stats.cog_unload()
            await economy.cog_unload()

    async def test_expiration_loop_survives_busy_database_and_retries(self):
        cog = TemporaryResources(SimpleNamespace(wait_until_ready=asyncio.Event().wait, get_guild=lambda _gid: None))
        await cog.cog_load()
        cog.expire.cancel()
        task = cog.expire.get_task()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await db.execute('INSERT INTO temporary_role_exclusions VALUES (1,2,3,0)')
        await db.conn.runtime.execute('PRAGMA busy_timeout=30')
        try:
            with closing(sqlite3.connect(db.DB_PATH, isolation_level=None)) as blocker:
                blocker.execute('BEGIN IMMEDIATE')
                await cog.expire()
                self.assertIsNotNone(await db.fetchone('SELECT 1 FROM temporary_role_exclusions'))
                blocker.execute('ROLLBACK')
            await cog.expire()
            self.assertIsNone(await db.fetchone('SELECT 1 FROM temporary_role_exclusions'))
        finally:
            await cog.cog_unload()

    async def test_notification_loop_survives_read_lock_but_not_schema_errors(self):
        path = Path('data/notify-test.sqlite')
        with closing(sqlite3.connect(path)) as setup:
            setup.execute('CREATE TABLE notify_jobs (id TEXT, active INTEGER)')
            setup.commit()
        async with aiosqlite.connect(path) as connection:
            await connection.execute('PRAGMA busy_timeout=30')
            cog = Notify(None)
            cog.conn = connection
            with closing(sqlite3.connect(path, isolation_level=None)) as blocker:
                blocker.execute('BEGIN EXCLUSIVE')
                await cog.notify_loop()
                blocker.execute('ROLLBACK')
            await cog.notify_loop()
            await connection.execute('DROP TABLE notify_jobs')
            await connection.commit()
            with self.assertRaises(sqlite3.OperationalError):
                await cog.notify_loop()
