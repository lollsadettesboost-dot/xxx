import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cogs.bump import BumpReminder, DISBOARD_BOT_ID
from utils import db


class BumpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.ready = asyncio.Event()
        self.channel = SimpleNamespace(id=12, mention='<#12>', send=AsyncMock(), permissions_for=Mock(return_value=SimpleNamespace(view_channel=True, send_messages=True)))
        self.guild = SimpleNamespace(id=1, me=object(), get_channel=Mock(return_value=self.channel))
        self.bot = SimpleNamespace(wait_until_ready=self.ready.wait, get_guild=Mock(return_value=self.guild))
        self.cog = BumpReminder(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await asyncio.sleep(0)
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_real_bump_is_scheduled_once(self):
        await self.cog.configure(self.ctx, self.channel)
        message = SimpleNamespace(guild=self.guild, author=SimpleNamespace(id=DISBOARD_BOT_ID), embeds=[SimpleNamespace(description='Bump done!')])
        with patch('cogs.bump.time.time', return_value=10000):
            await self.cog.on_message(message)
        self.assertEqual(await db.fetchone('SELECT due, sent FROM bump_reminders WHERE guild_id=?', 1), (17200, 0))
        with patch('cogs.bump.time.time', return_value=17200):
            await self.cog.ticker.coro(self.cog)
            await self.cog.ticker.coro(self.cog)
        self.channel.send.assert_awaited_once()
        self.assertTrue(BumpReminder.bumpchannel.checks)

    async def test_other_bots_do_not_schedule_reminders(self):
        await self.cog.configure(self.ctx, self.channel)
        message = SimpleNamespace(guild=self.guild, author=SimpleNamespace(id=1), embeds=[SimpleNamespace(description='Bump done!')])
        await self.cog.on_message(message)
        self.assertEqual(await db.fetchone('SELECT due FROM bump_reminders WHERE guild_id=?', 1), (None,))
