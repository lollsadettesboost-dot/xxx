import os
import asyncio
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.moderation import Moderation
from utils import db


class TimedBanTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.guild = SimpleNamespace(id=1, name='Server', get_member=lambda _: None, ban=AsyncMock(), unban=AsyncMock())
        self.bot = SimpleNamespace(wait_until_ready=AsyncMock(), get_cog=lambda _: None,
                                   get_guild=lambda _: self.guild)
        self.cog = Moderation(self.bot)
        await self.cog.cog_load()
        self.cog.unban_loop.cancel()
        self.ctx = SimpleNamespace(guild=self.guild, author=SimpleNamespace(id=2), send=AsyncMock())
        self.user = SimpleNamespace(id=3, name='Example')

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_ban_time_persists_schedule_and_reason(self):
        await Moderation.ban.callback(self.cog, self.ctx, self.user, reason='reason text --time 7d')
        self.guild.ban.assert_awaited_once()
        self.assertIn('reason text', self.guild.ban.await_args.kwargs['reason'])
        self.assertNotIn('--time', self.guild.ban.await_args.kwargs['reason'])
        row = await db.fetchone('SELECT unban_at FROM tempbans WHERE guild_id=? AND user_id=?', 1, 3)
        self.assertLess(abs(row[0] - (time.time() + 7 * 86400)), 5)

    async def test_invalid_time_does_not_ban(self):
        for value in ('--time nope', '--time', '--time 0s', '--time 1d --time 2d'):
            await Moderation.ban.callback(self.cog, self.ctx, self.user, reason=value)
        self.guild.ban.assert_not_awaited()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempbans'))

    async def test_permanent_ban_removes_previous_schedule(self):
        await db.execute('INSERT INTO tempbans VALUES (?,?,?)', 1, 3, int(time.time() + 100))
        await Moderation.ban.callback(self.cog, self.ctx, self.user, reason='plain --timer message')
        self.guild.ban.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempbans'))

    async def test_unban_failures_keep_schedule_for_retry(self):
        await db.execute('INSERT INTO tempbans VALUES (?,?,?)', 1, 3, int(time.time() - 1))
        self.guild.unban.side_effect = discord.HTTPException(SimpleNamespace(status=403, reason='Forbidden'), 'denied')
        await self.cog.unban_loop.coro(self.cog)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM tempbans'))
        self.guild.unban.side_effect = None
        await self.cog.unban_loop.coro(self.cog)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempbans'))

    async def test_unavailable_guild_keeps_schedule(self):
        await db.execute('INSERT INTO tempbans VALUES (?,?,?)', 1, 3, int(time.time() - 1))
        self.bot.get_guild = lambda _: None
        await self.cog.unban_loop.coro(self.cog)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM tempbans'))

    async def test_schedule_write_failure_reports_that_ban_succeeded(self):
        with patch('cogs.moderation.db.open_connection', AsyncMock(side_effect=RuntimeError('write failed'))):
            await Moderation.ban.callback(self.cog, self.ctx, self.user, reason='--time 1d')
        self.guild.ban.assert_awaited_once()
        self.assertIn('ban succeeded', str(self.ctx.send.await_args.kwargs['view'].to_components()).lower())

    async def test_expired_marked_ban_is_unbanned(self):
        await Moderation.ban.callback(self.cog, self.ctx, self.user, reason='--time 1s')
        marker = await db.fetchone('SELECT marker FROM tempban_markers WHERE guild_id=? AND user_id=?', 1, 3)
        await db.execute('UPDATE tempbans SET unban_at=? WHERE guild_id=? AND user_id=?', int(time.time() - 1), 1, 3)
        self.guild.fetch_ban = AsyncMock(return_value=SimpleNamespace(reason=marker[0]))
        await self.cog.unban_loop.coro(self.cog)
        self.guild.unban.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempbans'))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempban_markers'))

    async def test_replaced_ban_is_not_unbanned(self):
        await Moderation.ban.callback(self.cog, self.ctx, self.user, reason='--time 1s')
        await db.execute('UPDATE tempbans SET unban_at=? WHERE guild_id=? AND user_id=?', int(time.time() - 1), 1, 3)
        self.guild.fetch_ban = AsyncMock(return_value=SimpleNamespace(reason='A new ban'))
        await self.cog.unban_loop.coro(self.cog)
        self.guild.unban.assert_not_awaited()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempbans'))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tempban_markers'))

    async def test_unknown_ban_reason_retains_schedule(self):
        await Moderation.ban.callback(self.cog, self.ctx, self.user, reason='--time 1s')
        await db.execute('UPDATE tempbans SET unban_at=? WHERE guild_id=? AND user_id=?', int(time.time() - 1), 1, 3)
        self.guild.fetch_ban = AsyncMock(return_value=SimpleNamespace(reason=None))
        await self.cog.unban_loop.coro(self.cog)
        self.guild.unban.assert_not_awaited()
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM tempbans'))

    async def test_expiration_rechecks_schedule_after_concurrent_change(self):
        await db.execute('INSERT INTO tempbans VALUES (?,?,?)', 1, 3, int(time.time() - 1))
        lock = self.cog.ban_locks.setdefault((1, 3), asyncio.Lock())
        async with lock:
            expiry = asyncio.create_task(self.cog.unban_loop.coro(self.cog))
            await asyncio.sleep(0.05)
            await db.execute('DELETE FROM tempbans WHERE guild_id=? AND user_id=?', 1, 3)
        await expiry
        self.guild.unban.assert_not_awaited()
