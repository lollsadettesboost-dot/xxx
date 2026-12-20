import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.boosterroles import BoosterRoles
from utils import db


class BoosterRoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = BoosterRoles(None)
        await self.cog.cog_load()
        self.role = SimpleNamespace(id=4, name='Booster', delete=AsyncMock())
        roles = {}
        async def create(**kwargs):
            roles[4] = self.role
            return self.role
        self.guild = SimpleNamespace(id=1, create_role=AsyncMock(side_effect=create), get_role=lambda rid: roles.get(rid))
        self.author = SimpleNamespace(id=2, name='Member', premium_since=object(), add_roles=AsyncMock())
        self.ctx = SimpleNamespace(guild=self.guild, author=self.author, send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_create_only_once_under_concurrency(self):
        await asyncio.gather(*(BoosterRoles.booster_create.callback(self.cog, self.ctx) for _ in range(2)))
        self.guild.create_role.assert_awaited_once()
        self.author.add_roles.assert_awaited_once()
        self.assertEqual((await db.fetchone('SELECT role_id FROM booster_roles WHERE guild_id=1 AND user_id=2'))[0], 4)

    async def test_assignment_failure_removes_new_role(self):
        self.author.add_roles.side_effect = ValueError('failed')
        with self.assertRaises(ValueError):
            await BoosterRoles.booster_create.callback(self.cog, self.ctx)
        self.role.delete.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM booster_roles'))
