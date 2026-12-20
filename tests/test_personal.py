import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.personal import Personal
from utils import db


class PersonalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Personal()
        await self.cog.cog_load()
        self.user = SimpleNamespace(id=1, display_name='User', send=AsyncMock())
        self.ctx = SimpleNamespace(author=self.user, guild=SimpleNamespace(id=10), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_bio_reuses_profile_without_resetting_color(self):
        await db.execute('INSERT INTO profiles VALUES (?, ?, ?)', 1, 'old', '123456')
        await Personal.bio_set.callback(self.cog, self.ctx, text='new')
        self.assertEqual(await db.fetchone('SELECT bio, color FROM profiles WHERE user_id=?', 1), ('new', '123456'))

    async def test_diary_is_private_and_keeps_twenty_entries(self):
        for number in range(21):
            await Personal.diary_write.callback(self.cog, self.ctx, text=f'Entry {number}')
        await self.cog.send_diary(self.ctx)
        sent = str(self.user.send.await_args.kwargs['view'].to_components())
        self.assertIn('Entry 20', sent)
        self.assertNotIn('Entry 0', sent)
        channel = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertNotIn('Entry 20', channel)
        self.assertFalse(self.user.send.await_args.kwargs['allowed_mentions'].everyone)
