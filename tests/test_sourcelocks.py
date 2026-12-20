import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.automod import Automod
from cogs.sourcelocks import SourceLocks
from utils import db


class SourceLockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(get_context=AsyncMock(return_value=SimpleNamespace(prefix=None)))
        self.cog = SourceLocks(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())
        self.user = SimpleNamespace(id=2)

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_echo_is_per_server_persistent_and_skips_commands(self):
        await SourceLocks.uwulock.callback(self.cog, self.ctx, self.user)
        restored = SourceLocks(self.bot)
        await restored.cog_load()
        message = SimpleNamespace(guild=SimpleNamespace(id=2), author=self.user, content='hello', channel=SimpleNamespace(send=AsyncMock()))
        await restored.on_message(message)
        message.channel.send.assert_not_awaited()
        message.guild.id = 1
        await restored.on_message(message)
        message.channel.send.assert_awaited_once()
        self.assertIn('hewwo uwu', str(message.channel.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(message.channel.send.await_args.kwargs['allowed_mentions'].everyone)
        self.bot.get_context.return_value = SimpleNamespace(prefix=',')
        await restored.on_message(message)
        message.channel.send.assert_awaited_once()

    async def test_moderated_message_is_not_echoed(self):
        rules = SimpleNamespace(on_message=AsyncMock(return_value=True))
        locks = SimpleNamespace(on_message=AsyncMock())
        bot = SimpleNamespace(get_cog=lambda name: {'ChannelRules': rules, 'SourceLocks': locks}.get(name))
        automod = Automod(bot)
        automod.scan_existing = AsyncMock(return_value=False)
        member = Mock(spec=discord.Member)
        member.bot = False
        message = SimpleNamespace(guild=SimpleNamespace(id=1), author=member)
        await automod.on_message(message)
        locks.on_message.assert_not_awaited()
        rules.on_message.return_value = False
        await automod.on_message(message)
        locks.on_message.assert_awaited_once_with(message)
