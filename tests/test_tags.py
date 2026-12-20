import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord.ext import commands

from cogs.tags import Tags
from utils import db


class TagTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Tags(SimpleNamespace())
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=123), author=SimpleNamespace(id=55, mention='<@55>'), send=AsyncMock())

    async def asyncTearDown(self):
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_create_show_edit_and_remove(self):
        await Tags.tag_add.callback(self.cog, self.ctx, 'Welcome', content='Hi {user}!')
        await Tags.tag.callback(self.cog, self.ctx, name='WELCOME')
        sent = self.ctx.send.await_args.kwargs
        self.assertIn('Hi <@55>!', str(sent['view'].to_components()))
        self.assertFalse(sent['allowed_mentions'].everyone)
        await Tags.tag_edit.callback(self.cog, self.ctx, 'welcome', content='Updated')
        self.assertEqual(await db.fetchone('SELECT content, author_id FROM custom_tags WHERE guild_id=? AND name=?', 123, 'welcome'), ('Updated', 55))
        await Tags.tag_remove.callback(self.cog, self.ctx, 'WELCOME')
        self.assertIsNone(await db.fetchone('SELECT content FROM custom_tags WHERE guild_id=? AND name=?', 123, 'welcome'))

    async def test_guild_isolation_and_permission_checks(self):
        await Tags.tag_add.callback(self.cog, self.ctx, 'greeting', content='hello')
        self.ctx.guild.id = 124
        await Tags.tag.callback(self.cog, self.ctx, name='greeting')
        self.assertIn('Tag not found', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertTrue(Tags.tag_add.checks)
        self.assertTrue(Tags.tag_edit.checks)
        self.assertTrue(Tags.tag_remove.checks)
        with self.assertRaises(commands.NoPrivateMessage):
            await self.cog.cog_check(SimpleNamespace(guild=None))
