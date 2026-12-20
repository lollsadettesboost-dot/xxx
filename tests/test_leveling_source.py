import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.leveling import Leveling, needed
from utils import db


class LevelingSourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Leveling(None)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())
        self.user = SimpleNamespace(id=9)

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_setlevel_preserves_total_xp_invariant_and_reset_is_scoped(self):
        for level in (0, 1, 2, 7, 100):
            await Leveling.setlevel.callback(self.cog, self.ctx, self.user, level)
            row = await db.fetchone('SELECT level,xp,total FROM levels WHERE guild_id=1 AND user_id=9')
            self.assertEqual(row, (level, 0, sum(needed(i) for i in range(level))))
        await db.execute('INSERT INTO levels VALUES (2,9,3,4,500)')
        await Leveling.resetxp.callback(self.cog, self.ctx, self.user)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM levels WHERE guild_id=1 AND user_id=9'))
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM levels WHERE guild_id=2 AND user_id=9'))

    async def test_negative_level_is_rejected(self):
        await Leveling.setlevel.callback(self.cog, self.ctx, self.user, -1)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM levels'))
