import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.securitylimits import SecurityLimits
from utils import db


class SecurityLimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = SecurityLimits()
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_settings_are_stored_without_modifying_existing_antinuke(self):
        await db.execute('INSERT INTO antinuke VALUES (?, ?, ?)', 1, 1, 'ban')
        await SecurityLimits.setlimit.callback(self.cog, self.ctx, 'ban', 3, 10)
        await SecurityLimits.setpunishment.callback(self.cog, self.ctx, 'ban', 'kick')
        self.assertEqual(await db.fetchone('SELECT count,seconds,punishment FROM security_action_settings WHERE guild_id=? AND action=?', 1, 'ban'), (3, 10, 'kick'))
        self.assertEqual(await db.fetchone('SELECT enabled,punishment FROM antinuke WHERE guild_id=?', 1), (1, 'ban'))
