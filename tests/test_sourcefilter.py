import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.automod import Automod
from cogs.sourcefilter import SourceFilter
from utils import db


class SourceFilterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = SourceFilter(None)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())
        self.author = SimpleNamespace(id=3, guild_permissions=discord.Permissions.none(), roles=[], timeout=AsyncMock(), mention='<@3>')
        self.message = SimpleNamespace(guild=SimpleNamespace(id=1), author=self.author, channel=SimpleNamespace(id=2, send=AsyncMock()),
                                       content='https://example.com', mentions=[], delete=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_toggle_persists_and_scans_once(self):
        await SourceFilter.antilinks.callback(self.cog, self.ctx)
        restored = SourceFilter(None)
        await restored.cog_load()
        self.assertTrue(restored.config(1)['links'])
        await restored.scan(self.message)
        self.message.delete.assert_awaited_once()
        self.message.channel.send.assert_awaited_once()
        self.author.timeout.assert_not_awaited()

    async def test_source_filter_exemption_and_punishment(self):
        config = self.cog.config(1)
        config.update(enabled=True, invites=True, punishments={'invites': 5}, channels=[2])
        self.message.content = 'discord.gg/test'
        await self.cog.scan(self.message)
        self.message.delete.assert_not_awaited()
        config['channels'].clear()
        await self.cog.scan(self.message)
        self.message.delete.assert_awaited_once()
        self.author.timeout.assert_awaited_once()

    async def test_original_automod_takes_priority_and_whitelist_applies(self):
        source = SimpleNamespace(configs={1: {'enabled': True}}, scan=AsyncMock())
        original = Automod(SimpleNamespace(get_cog=lambda name: source if name == 'SourceFilter' else None))
        original.scan_existing = AsyncMock(return_value=True)
        original.whitelisted = AsyncMock(return_value=False)
        member = Mock(spec=discord.Member)
        member.bot = False
        message = SimpleNamespace(guild=SimpleNamespace(id=1), author=member)
        await original.on_message(message)
        source.scan.assert_not_awaited()
        original.scan_existing.return_value = False
        original.whitelisted.return_value = True
        await original.on_message(message)
        source.scan.assert_not_awaited()
        original.whitelisted.return_value = False
        await original.on_message(message)
        source.scan.assert_awaited_once_with(message)

    async def test_original_automod_still_applies_its_punishment(self):
        original = Automod(None)
        original.cfg = AsyncMock(return_value={'enabled': True, 'modules': ['link'], 'words': None, 'punishment': 'timeout:2'})
        original.check = Mock(return_value='Link')
        original.whitelisted = AsyncMock(return_value=False)
        self.message.guild.owner_id = 99
        self.author.guild_permissions = discord.Permissions.none()
        self.assertTrue(await original.scan_existing(self.message))
        self.message.delete.assert_awaited_once()
        self.author.timeout.assert_awaited_once()
        self.message.channel.send.assert_awaited_once()

    async def test_source_filter_and_channel_rules_run_in_order_once(self):
        source = SimpleNamespace(configs={1: {'enabled': True}}, scan=AsyncMock(return_value=True))
        rules = SimpleNamespace(on_message=AsyncMock())
        original = Automod(SimpleNamespace(get_cog=lambda name: {'SourceFilter': source, 'ChannelRules': rules}.get(name)))
        original.scan_existing = AsyncMock(return_value=False)
        original.whitelisted = AsyncMock(return_value=False)
        member = Mock(spec=discord.Member)
        member.bot = False
        message = SimpleNamespace(guild=SimpleNamespace(id=1), author=member)
        await original.on_message(message)
        rules.on_message.assert_not_awaited()
        source.scan.return_value = False
        await original.on_message(message)
        rules.on_message.assert_awaited_once_with(message)
