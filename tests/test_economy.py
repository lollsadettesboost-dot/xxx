import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.economy import Economy
from utils import db


class EconomyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Economy()
        await self.cog.cog_load()
        self.author = SimpleNamespace(id=1, display_name='A')
        self.other = SimpleNamespace(id=2, display_name='B')
        self.ctx = SimpleNamespace(author=self.author, send=AsyncMock())

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_concurrent_daily_and_transfers_are_atomic(self):
        await asyncio.gather(*(self.cog.reward(self.ctx, 'daily', 86400, 500) for _ in range(5)))
        async with self.cog.transaction():
            self.assertEqual((await self.cog.account(1))[0], 500)
        await asyncio.gather(*(Economy.transfer.callback(self.cog, self.ctx, self.other, 200) for _ in range(4)))
        async with self.cog.transaction():
            self.assertEqual(await self.cog.account(1), (100, 0))
            self.assertEqual(await self.cog.account(2), (400, 0))

    async def test_bank_and_rollback(self):
        await self.cog.reward(self.ctx, 'daily', 86400, 500)
        await self.cog.move_bank(self.ctx, 'all', True)
        await self.cog.move_bank(self.ctx, '200', False)
        async with self.cog.transaction():
            self.assertEqual(await self.cog.account(1), (200, 300))
        with self.assertRaises(RuntimeError):
            async with self.cog.transaction():
                await self.cog.change(1, -100, 'Test')
                raise RuntimeError('rollback')
        async with self.cog.transaction():
            self.assertEqual(await self.cog.account(1), (200, 300))

    async def test_balance_and_bank_cards_report_committed_amounts(self):
        await self.cog.reward(self.ctx, 'daily', 86400, 500)
        await self.cog.move_bank(self.ctx, '200', True)
        moved = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('`300`', moved)
        self.assertIn('`200`', moved)
        await Economy.balance.callback(self.cog, self.ctx)
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('`500`', text)
        self.assertIn('`300`', text)
        self.assertIn('`200`', text)

    async def test_loans_businesses_and_admin_permissions(self):
        await Economy.loan.callback(self.cog, self.ctx, '500')
        await Economy.business_buy.callback(self.cog, self.ctx, 'lemonstand')
        async with self.cog.transaction():
            self.assertEqual(await self.cog.account(1), (0, 0))
            await self.cog.change(1, 575, 'Test')
        await Economy.loan.callback(self.cog, self.ctx, 'repay')
        async with self.cog.lock:
            async with self.cog.conn.execute('SELECT amount FROM economy_loans WHERE user_id=?', (1,)) as cur:
                self.assertIsNone(await cur.fetchone())
            async with self.cog.conn.execute('SELECT name FROM economy_businesses WHERE user_id=?', (1,)) as cur:
                self.assertEqual(await cur.fetchone(), ('lemonstand',))
        self.assertTrue(Economy.addbalance.checks)
        self.assertTrue(Economy.resetbalance.checks)

    async def test_invalid_or_unfunded_bet_does_not_change_balance(self):
        await self.cog.reward(self.ctx, 'daily', 86400, 500)
        await self.cog.play_bet(self.ctx, 1000, -1000, 'Test')
        await self.cog.play_bet(self.ctx, -1, 1, 'Test')
        async with self.cog.transaction():
            self.assertEqual((await self.cog.account(1))[0], 500)

    async def test_tax_setting_does_not_change_transfers(self):
        self.ctx.guild = SimpleNamespace(id=10)
        self.author.guild_permissions = SimpleNamespace(administrator=True)
        await Economy.tax.callback(self.cog, self.ctx, 20)
        await self.cog.reward(self.ctx, 'daily', 86400, 500)
        await Economy.transfer.callback(self.cog, self.ctx, self.other, 200)
        async with self.cog.transaction():
            self.assertEqual(await self.cog.account(1), (300, 0))
            self.assertEqual(await self.cog.account(2), (200, 0))
        await Economy.tax.callback(self.cog, self.ctx)
        self.assertIn('informational', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_objectives_track_real_daily_bet_and_messages(self):
        day = 20000
        messages = [SimpleNamespace(id=i, guild=object(), author=SimpleNamespace(id=1, bot=False)) for i in range(8)]
        with patch('cogs.economy.time.time', return_value=day * 86400 + 1):
            await asyncio.gather(*(self.cog.on_message(message) for message in messages))
            await self.cog.reward(self.ctx, 'daily', 86400, 500)
            await self.cog.play_bet(self.ctx, 1000, 1000, 'Test', coinflip_won=True)
            async with self.cog.lock:
                async with self.cog.conn.execute('SELECT daily,coinflip,messages FROM economy_objectives WHERE user_id=1 AND day=?', (day,)) as cur:
                    self.assertEqual(await cur.fetchone(), (1, 0, 5))
            await self.cog.play_bet(self.ctx, 10, 10, 'Test', coinflip_won=True)
            await Economy.objectives.callback(self.cog, self.ctx)
            rendered = str(self.ctx.send.await_args.kwargs['view'].to_components())
            self.assertIn('5/5', rendered)
            async with self.cog.lock:
                async with self.cog.conn.execute('SELECT daily,coinflip,messages FROM economy_objectives WHERE user_id=1 AND day=?', (day,)) as cur:
                    self.assertEqual(await cur.fetchone(), (1, 1, 5))
        with patch('cogs.economy.time.time', return_value=(day + 1) * 86400):
            await Economy.objectives.callback(self.cog, self.ctx)
            self.assertIn('0/5', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_duplicate_message_events_only_count_once(self):
        message = SimpleNamespace(id=3, guild=object(), author=SimpleNamespace(id=1, bot=False))
        await asyncio.gather(*(self.cog.on_message(message) for _ in range(5)))
        async with self.cog.lock:
            async with self.cog.conn.execute('SELECT messages FROM economy_objectives WHERE user_id=1') as cursor:
                self.assertEqual((await cursor.fetchone())[0], 1)
