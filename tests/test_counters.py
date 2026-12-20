import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cogs.counters import Counters
from utils import db


class CounterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Counters()
        await self.cog.cog_load()
        self.channel = SimpleNamespace(id=2, name='old', mention='<#2>', edit=AsyncMock(),
                                       permissions_for=Mock(return_value=SimpleNamespace(manage_channels=True, view_channel=True)))
        self.guild = SimpleNamespace(id=1, me=object(), member_count=4, members=[], chunked=True,
                                     get_channel=Mock(return_value=self.channel))
        self.ctx = SimpleNamespace(guild=self.guild, author=SimpleNamespace(id=3), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_counter_updates_on_member_change_and_deletes(self):
        await Counters.counter_create.callback(self.cog, self.ctx, 'Members', self.channel, 'members')
        self.assertEqual(await db.fetchone('SELECT name, value FROM channel_counters WHERE guild_id=?', 1), ('Members', 4))
        self.guild.member_count = 5
        await self.cog.on_member_join(SimpleNamespace(guild=self.guild))
        self.assertEqual(self.channel.edit.await_args.kwargs['name'], 'Members: 5')
        self.assertEqual(await db.fetchone('SELECT value FROM channel_counters WHERE guild_id=?', 1), (5,))
        await Counters.counter_delete.callback(self.cog, self.ctx, 'members')
        self.assertIsNone(await db.fetchone('SELECT 1 FROM channel_counters WHERE guild_id=?', 1))
        self.assertTrue(Counters.counter_create.checks and Counters.counter_delete.checks)
