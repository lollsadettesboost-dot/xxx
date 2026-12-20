import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.modnotes import ModNotes
from utils import db


class ModerationNotesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = ModNotes()
        await self.cog.cog_load()
        self.user = SimpleNamespace(id=55, display_name='Example')
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), author=SimpleNamespace(id=10, send=AsyncMock()), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_notes_are_guild_scoped_and_sent_privately(self):
        await ModNotes.note.callback(self.cog, self.ctx, self.user, text='Private detail')
        await ModNotes.notes.callback(self.cog, self.ctx, self.user)
        attachment = self.ctx.author.send.await_args.kwargs['file']
        self.assertIn('Private detail', attachment.fp.read().decode())
        self.assertNotIn('Private detail', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.ctx.guild.id = 2
        await ModNotes.notes.callback(self.cog, self.ctx, self.user)
        self.ctx.author.send.assert_awaited_once()
        await ModNotes.clearnotes.callback(self.cog, self.ctx, self.user)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM moderator_notes WHERE guild_id=?', 1))
        self.ctx.guild.id = 1
        await ModNotes.clearnotes.callback(self.cog, self.ctx, self.user)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM moderator_notes WHERE guild_id=?', 1))
        self.assertTrue(ModNotes.note.checks and ModNotes.notes.checks and ModNotes.clearnotes.checks)
