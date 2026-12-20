import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.automod import Automod
from cogs.wordblacklist import WordBlacklist
from utils import db


class WordBlacklistTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = WordBlacklist(None)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_words_persist_per_server_and_delete_matching_messages(self):
        await WordBlacklist.add.callback(self.cog, self.ctx, word='Test')
        restored = WordBlacklist(None)
        await restored.cog_load()
        member = SimpleNamespace(guild_permissions=discord.Permissions.none(), mention='<@2>')
        message = SimpleNamespace(guild=SimpleNamespace(id=1), author=member, content='a TEST here', delete=AsyncMock(), channel=SimpleNamespace(send=AsyncMock()))
        self.assertTrue(await restored.scan(message))
        message.delete.assert_awaited_once()
        message.guild.id = 2
        self.assertFalse(await restored.scan(message))
        member.guild_permissions = discord.Permissions(manage_messages=True)
        message.guild.id = 1
        self.assertFalse(await restored.scan(message))
        await WordBlacklist.clear.callback(restored, self.ctx)
        self.assertFalse(restored.words)

    async def test_whitelisted_message_is_not_scanned(self):
        blacklist = SimpleNamespace(words={1: {'test'}}, scan=AsyncMock(return_value=True))
        automod = Automod(SimpleNamespace(get_cog=lambda name: blacklist if name == 'WordBlacklist' else None))
        automod.scan_existing = AsyncMock(return_value=False)
        automod.whitelisted = AsyncMock(return_value=True)
        member = Mock(spec=discord.Member)
        member.bot = False
        await automod.on_message(SimpleNamespace(guild=SimpleNamespace(id=1), author=member))
        blacklist.scan.assert_not_awaited()
