import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.securitybindings import SecurityBindings
from utils import db


class SecurityBindingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = SecurityBindings()
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_staff_role_label_does_not_grant_whitelist_exemption(self):
        role = Mock(spec=discord.Role)
        role.id, role.is_default = 22, Mock(return_value=False)
        await SecurityBindings.bind_staff.callback(self.cog, self.ctx, role)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM security_role_labels WHERE guild_id=? AND role_id=?', 1, 22))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', 1, 22))
        self.assertIn('informational', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await SecurityBindings.protect.callback(self.cog, self.ctx, role)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM security_role_labels WHERE guild_id=? AND role_id=?', 1, 22))

    async def test_protect_user_uses_existing_whitelist(self):
        user = SimpleNamespace(id=42)
        await SecurityBindings.protect.callback(self.cog, self.ctx, user)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', 1, 42))
        await db.execute('INSERT INTO antinuke (guild_id,enabled) VALUES (?,?)', 1, 1)
        await SecurityBindings.protect.callback(self.cog, self.ctx, user)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', 1, 42))
        await SecurityBindings.protect.callback(self.cog, self.ctx, user)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', 1, 42))
        self.assertTrue(SecurityBindings.bind_staff.checks and SecurityBindings.staffrole.checks and SecurityBindings.protect.checks)


if __name__ == '__main__':
    unittest.main()
