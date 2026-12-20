import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.confessions import Confessions
from utils import db


class ConfessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Confessions()
        await self.cog.cog_load()
        await db.execute('INSERT INTO confession_settings (guild_id, channel_id) VALUES (?, ?)', 1, 2)
        self.channel = SimpleNamespace(send=AsyncMock())
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1, get_channel=Mock(return_value=self.channel)),
                                   message=SimpleNamespace(delete=AsyncMock()), author=SimpleNamespace(send=AsyncMock()), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_deletion_failure_never_posts(self):
        failure = discord.HTTPException(SimpleNamespace(status=403, reason='Forbidden'), 'failure')
        self.ctx.message.delete.side_effect = failure
        await Confessions.confess.callback(self.cog, self.ctx, text='Private content')
        self.channel.send.assert_not_awaited()
        self.assertIn('not posted', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_post_after_deletion_and_count_without_saving_text(self):
        async def send(**kwargs):
            self.ctx.message.delete.assert_awaited_once()
            self.assertIn('Private content', str(kwargs['view'].to_components()))
            self.assertFalse(kwargs['allowed_mentions'].everyone)
        self.channel.send.side_effect = send
        await Confessions.confess.callback(self.cog, self.ctx, text='Private content')
        self.ctx.author.send.assert_awaited_once()
        self.ctx.send.assert_not_awaited()
        self.assertEqual(await db.fetchone('SELECT count FROM confession_settings WHERE guild_id=?', 1), (1,))
        self.assertTrue(Confessions.confessions.checks)
