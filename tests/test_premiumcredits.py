import asyncio
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.premiumcredits import PremiumCredits
from cogs.owner import Owner
from utils import db


class PremiumCreditTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = PremiumCredits()
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=5), guild=SimpleNamespace(id=10), send=AsyncMock())

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_concurrent_boosts_cannot_exceed_plan_and_do_not_activate_server_premium(self):
        await self.cog.grant(5, 'basic')
        await asyncio.gather(*(PremiumCredits.boost.callback(self.cog, self.ctx) for _ in range(6)))
        plan, used = await self.cog.status(5)
        self.assertEqual((plan[0], used), ('basic', 3))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM premium WHERE guild_id=?', 10))

    async def test_regrant_revoke_and_expiry_remove_allocations(self):
        await self.cog.grant(5, 'basic')
        await PremiumCredits.boost.callback(self.cog, self.ctx)
        await self.cog.grant(5, 'pro')
        self.assertEqual((await self.cog.status(5))[1], 0)
        await PremiumCredits.boost.callback(self.cog, self.ctx)
        await self.cog.revoke(5)
        self.assertEqual(await self.cog.status(5), (None, 0))
        await self.cog.grant(5, 'basic')
        await PremiumCredits.boost.callback(self.cog, self.ctx)
        async with self.cog.transaction():
            await self.cog.conn.execute('UPDATE premium_credit_plans SET expires=? WHERE user_id=?', (int(time.time()) - 1, 5))
        self.assertEqual(await self.cog.status(5), (None, 0))

    async def test_user_plan_grant_and_revoke_remain_owner_only(self):
        self.assertTrue(Owner.premium_grant_user.checks)
        self.assertTrue(Owner.premium_revoke_user.checks)
