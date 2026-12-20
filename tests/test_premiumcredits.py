import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.premiumcredits import PremiumCredits
from cogs.owner import Owner
from utils import db


class FreeBoostTests(unittest.IsolatedAsyncioTestCase):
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
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_boosts_need_no_plan_and_have_no_premium_quota(self):
        await asyncio.gather(*(PremiumCredits.boost.callback(self.cog, self.ctx) for _ in range(20)))
        async with self.cog.transaction():
            async with self.cog.conn.execute('SELECT amount FROM premium_credit_boosts WHERE user_id=? AND guild_id=?', (5, 10)) as cursor:
                self.assertEqual((await cursor.fetchone())[0], 20)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM premium WHERE guild_id=?', 10))
        self.assertIn('free', str(self.ctx.send.await_args.kwargs['view'].to_components()).lower())

    async def test_expired_legacy_plan_and_allocations_are_preserved(self):
        async with self.cog.transaction():
            await self.cog.conn.execute('INSERT INTO premium_credit_plans VALUES (?,?,?)', (5, 'basic', 1))
            await self.cog.conn.execute('INSERT INTO premium_credit_boosts VALUES (?,?,?)', (5, 10, 3))
        await self.cog.cog_unload()
        self.cog = PremiumCredits()
        await self.cog.cog_load()
        await PremiumCredits.boost.callback(self.cog, self.ctx)
        async with self.cog.transaction():
            async with self.cog.conn.execute('SELECT plan,expires FROM premium_credit_plans WHERE user_id=5') as cursor:
                self.assertEqual(await cursor.fetchone(), ('basic', 1))
            async with self.cog.conn.execute('SELECT amount FROM premium_credit_boosts WHERE user_id=5 AND guild_id=10') as cursor:
                self.assertEqual((await cursor.fetchone())[0], 4)
        await PremiumCredits.unboost.callback(self.cog, self.ctx)
        async with self.cog.transaction():
            async with self.cog.conn.execute('SELECT COUNT(*) FROM premium_credit_boosts WHERE user_id=5') as cursor:
                self.assertEqual((await cursor.fetchone())[0], 0)
            async with self.cog.conn.execute('SELECT COUNT(*) FROM premium_credit_plans WHERE user_id=5') as cursor:
                self.assertEqual((await cursor.fetchone())[0], 1)

    async def test_retired_premium_commands_do_not_change_entitlements(self):
        await db.execute('INSERT INTO premium VALUES (?,?)', 10, 0)
        owner = Owner(None)
        await Owner.premium_remove.callback(owner, self.ctx, 10)
        await Owner.premium_grant_user.callback(owner, self.ctx, self.ctx.author, 'basic')
        await Owner.premium_revoke_user.callback(owner, self.ctx, self.ctx.author)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM premium WHERE guild_id=?', 10))
        self.assertIn('no longer require', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(Owner.premium_grant_user.checks)
        self.assertFalse(Owner.premium_revoke_user.checks)


if __name__ == '__main__':
    unittest.main()
