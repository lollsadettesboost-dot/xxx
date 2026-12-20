import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.automod import Automod
from cogs.securityextras import SecurityExtras
from utils import db


class SecurityExtraTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(get_cog=lambda name: None, user=SimpleNamespace(id=99))
        self.cog = SecurityExtras(self.bot)
        await self.cog.cog_load()
        self.cog.honeypots.add((1, 2))
        self.author = SimpleNamespace(id=3, guild_permissions=discord.Permissions(administrator=True), ban=AsyncMock())
        self.message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2), author=self.author, delete=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_honeypot_exempts_admin_and_records_successful_ban(self):
        self.assertFalse(await self.cog.scan(self.message))
        self.author.ban.assert_not_awaited()
        self.author.guild_permissions = discord.Permissions.none()
        self.assertTrue(await self.cog.scan(self.message))
        self.message.delete.assert_awaited_once()
        self.author.ban.assert_awaited_once()
        self.assertEqual((await db.fetchone('SELECT kind FROM security_incidents WHERE guild_id=1'))[0], 'Honeypot')

    async def test_honeypot_stops_other_moderation(self):
        security = SimpleNamespace(scan=AsyncMock(return_value=True))
        automod = Automod(SimpleNamespace(get_cog=lambda name: security if name == 'SecurityExtras' else None))
        automod.scan_existing = AsyncMock()
        member = Mock(spec=discord.Member)
        member.bot = False
        await automod.on_message(SimpleNamespace(guild=SimpleNamespace(id=1), author=member))
        automod.scan_existing.assert_not_awaited()
