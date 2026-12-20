import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.moderation import Moderation
from utils import db


class WarningThresholdTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(wait_until_ready=AsyncMock(), get_cog=lambda name: None)
        self.cog = Moderation(self.bot)
        await self.cog.cog_load()
        self.cog.unban_loop.cancel()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name='Server'), author=SimpleNamespace(id=2), send=AsyncMock())
        self.user = SimpleNamespace(id=3, name='Member', timeout=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_concurrent_warnings_apply_threshold_once(self):
        await Moderation.warnthreshold.callback(self.cog, self.ctx, '1', 'mute')
        with patch('cogs.moderation.can_act', return_value=None), patch('cogs.moderation.dm', AsyncMock(return_value=True)):
            await asyncio.gather(*(Moderation.warn.callback(self.cog, self.ctx, self.user, reason='test') for _ in range(2)))
        self.user.timeout.assert_awaited_once()
        self.assertEqual(self.user.timeout.await_args.args[0].total_seconds(), 600)
        self.assertEqual((await db.fetchone('SELECT COUNT(*) FROM warnings WHERE guild_id=1 AND user_id=3'))[0], 2)
        await Moderation.warnthreshold.callback(self.cog, self.ctx, 'remove', '1')
        self.assertIsNone(await db.fetchone('SELECT 1 FROM warning_thresholds'))

    async def test_bad_threshold_is_rejected(self):
        await Moderation.warnthreshold.callback(self.cog, self.ctx, '0', 'ban')
        self.assertIsNone(await db.fetchone('SELECT 1 FROM warning_thresholds'))
