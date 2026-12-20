import asyncio
import os
import tempfile
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cogs.birthdays import Birthdays
from utils import db


class BirthdayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.channel = SimpleNamespace(id=12, mention='<#12>', send=AsyncMock(), permissions_for=Mock(return_value=SimpleNamespace(view_channel=True, send_messages=True)))
        self.member = SimpleNamespace(id=55, display_name='Friend')
        self.guild = SimpleNamespace(id=1, me=object(), get_member=Mock(return_value=self.member), get_channel=Mock(return_value=self.channel))
        self.ready = asyncio.Event()
        self.bot = SimpleNamespace(get_guild=Mock(return_value=self.guild), wait_until_ready=self.ready.wait)
        self.cog = Birthdays(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(author=self.member, guild=self.guild, send=AsyncMock())

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await asyncio.sleep(0)
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_date_validation_and_removal(self):
        await Birthdays.birthday_set.callback(self.cog, self.ctx, 31, 2)
        self.assertIsNone(await db.fetchone('SELECT * FROM birthdays WHERE user_id=?', 55))
        await Birthdays.birthday_set.callback(self.cog, self.ctx, 29, 2)
        self.assertEqual(await db.fetchone('SELECT day, month FROM birthdays WHERE user_id=?', 55), (29, 2))
        await Birthdays.birthday_remove.callback(self.cog, self.ctx)
        self.assertIsNone(await db.fetchone('SELECT * FROM birthdays WHERE user_id=?', 55))

    async def test_announcement_is_not_duplicated(self):
        now = date.today()
        await Birthdays.birthday_set.callback(self.cog, self.ctx, now.day, now.month)
        await Birthdays.birthday_channel.callback(self.cog, self.ctx, self.channel)
        await self.cog.announce_birthdays.coro(self.cog)
        await self.cog.announce_birthdays.coro(self.cog)
        self.channel.send.assert_awaited_once()
        self.assertTrue(Birthdays.birthday_channel.checks)
