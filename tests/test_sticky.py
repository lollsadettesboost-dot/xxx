import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.automation import Automation
from utils import db


class StickyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(get_context=AsyncMock(return_value=SimpleNamespace(command=None)))
        self.cog = Automation(self.bot)
        await self.cog.cog_load()
        self.first = SimpleNamespace(id=111, delete=AsyncMock())
        self.second = SimpleNamespace(id=222, delete=AsyncMock())
        self.channel = SimpleNamespace(id=456, send=AsyncMock(side_effect=[self.first, self.second]),
                                       fetch_message=AsyncMock(return_value=self.first))
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=123), channel=self.channel, send=AsyncMock())

    async def asyncTearDown(self):
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_sticky_refresh_persists_and_can_be_removed(self):
        await Automation.sticky.callback(self.cog, self.ctx, content='hello everyone')
        self.assertEqual(self.cog.stickies[456], (123, 'hello everyone', 111))
        message = SimpleNamespace(guild=self.ctx.guild, author=SimpleNamespace(bot=False), content='hi',
                                  channel=self.channel, add_reaction=AsyncMock())
        await self.cog.on_message(message)
        self.first.delete.assert_awaited_once()
        self.assertEqual(self.cog.stickies[456], (123, 'hello everyone', 222))
        restored = Automation(self.bot)
        await restored.cog_load()
        self.assertEqual(restored.stickies[456], (123, 'hello everyone', 222))
        self.channel.fetch_message.return_value = self.second
        await Automation.sticky.callback(restored, self.ctx, content='off')
        self.second.delete.assert_awaited_once()
        self.assertEqual(await db.fetchall('SELECT * FROM sticky_messages'), [])
        self.assertTrue(Automation.sticky.checks)

    async def test_sticky_command_itself_does_not_trigger_refresh(self):
        self.cog.stickies[456] = (123, 'hello', 111)
        self.bot.get_context.return_value = SimpleNamespace(command=SimpleNamespace(qualified_name='sticky'))
        message = SimpleNamespace(guild=self.ctx.guild, author=SimpleNamespace(bot=False), content=',sticky off',
                                  channel=self.channel, add_reaction=AsyncMock())
        await self.cog.on_message(message)
        self.channel.send.assert_not_awaited()
        self.channel.fetch_message.assert_not_awaited()

    async def test_forbidden_deletion_does_not_create_duplicate_sticky(self):
        self.cog.stickies[456] = (123, 'hello', 111)
        response = SimpleNamespace(status=403, reason='Forbidden')
        self.channel.fetch_message.side_effect = discord.Forbidden(response, 'denied')
        message = SimpleNamespace(guild=self.ctx.guild, author=SimpleNamespace(bot=False), content='hi',
                                  channel=self.channel, add_reaction=AsyncMock())
        await self.cog.on_message(message)
        self.channel.send.assert_not_awaited()
        self.assertEqual(self.cog.stickies[456], (123, 'hello', 111))
