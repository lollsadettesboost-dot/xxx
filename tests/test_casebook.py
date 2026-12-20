import asyncio
import os
import tempfile
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.casebook import CaseBook
from cogs.moderation import Moderation
from utils import db


class CaseBookTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.book = CaseBook(None)
        await self.book.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name='Server'), author=SimpleNamespace(id=4), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_scoped_numbering_and_no_reuse_after_deletion(self):
        ids = await asyncio.gather(*(self.book.record(1, 'warn', 5, 4, str(i)) for i in range(4)))
        self.assertEqual(sorted(ids), [1, 2, 3, 4])
        self.assertEqual(await self.book.record(2, 'ban', 5, 4, 'other server'), 1)
        await CaseBook.deletecase.callback(self.book, self.ctx, 4)
        self.assertEqual(await self.book.record(1, 'warn', 5, 4, 'new'), 5)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM moderation_cases WHERE guild_id=2 AND number=1'))

    async def test_kick_records_only_after_success(self):
        cases = SimpleNamespace(record=AsyncMock())
        cog = Moderation(SimpleNamespace(get_cog=lambda name: cases))
        user = SimpleNamespace(id=5, name='User', kick=AsyncMock(side_effect=ValueError('failed')))
        with patch('cogs.moderation.can_act', return_value=None), patch('cogs.moderation.dm', AsyncMock(return_value=True)):
            with self.assertRaises(ValueError):
                await Moderation.kick.callback(cog, self.ctx, user, reason='test')
            cases.record.assert_not_awaited()
            user.kick.side_effect = None
            await Moderation.kick.callback(cog, self.ctx, user, reason='test')
            cases.record.assert_awaited_once_with(1, 'kick', 5, 4, 'test')

    async def test_failed_case_does_not_commit_counter_on_later_write(self):
        await db.execute("CREATE TRIGGER reject_case BEFORE INSERT ON moderation_cases BEGIN SELECT RAISE(ABORT, 'failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.book.record(1, 'warn', 5, 4, 'test')
        await db.execute('INSERT INTO guilds(guild_id,prefix) VALUES (?,?)', 1, '!')
        self.assertIsNone(await db.fetchone('SELECT next_number FROM moderation_case_counters WHERE guild_id=1'))
