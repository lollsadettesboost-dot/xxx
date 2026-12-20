import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.antiraid import AntiRaid
from utils import db


class FakeChannel:
    def __init__(self, channel_id, previous):
        self.id, self.value = channel_id, previous
        self.set_permissions = AsyncMock(side_effect=self.set_value)

    def overwrites_for(self, role):
        return discord.PermissionOverwrite(send_messages=self.value, view_channel=True)

    async def set_value(self, role, *, overwrite, reason):
        self.value = overwrite.send_messages


class AntiRaidTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.ready = asyncio.Event()
        self.channels = [FakeChannel(1, None), FakeChannel(2, False), FakeChannel(3, True)]
        self.guild = SimpleNamespace(id=9, text_channels=self.channels, default_role=object(),
            owner=SimpleNamespace(send=AsyncMock()), get_channel=lambda cid: next((c for c in self.channels if c.id == cid), None))
        permissions = SimpleNamespace(manage_roles=True, kick_members=True, ban_members=True, moderate_members=True)
        self.guild.me = SimpleNamespace(guild_permissions=permissions)
        self.bot = SimpleNamespace(wait_until_ready=self.ready.wait, get_guild=Mock(return_value=self.guild))
        self.cog = AntiRaid(self.bot)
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

    async def test_lockdown_restores_only_its_own_overwrites(self):
        await self.cog.set_config(9, 'threshold', 2)
        await AntiRaid.antiraid_on.callback(self.cog, self.ctx)
        first = SimpleNamespace(guild=self.guild, kick=AsyncMock())
        second = SimpleNamespace(guild=self.guild, kick=AsyncMock())
        await self.cog.on_member_join(first)
        first.kick.assert_not_awaited()
        await self.cog.on_member_join(second)
        second.kick.assert_awaited_once()
        self.assertEqual([c.value for c in self.channels], [False, False, False])
        self.guild.owner.send.assert_awaited_once()
        self.channels[2].value = None  # An administrator changed this during lockdown.
        await self.cog.restore_channels(self.guild)
        self.assertEqual([c.value for c in self.channels], [None, False, None])
        self.assertEqual(await db.fetchall('SELECT * FROM anti_raid_overwrites'), [])
        self.assertEqual((await self.cog.config(9))[4], 0)
        self.assertTrue(AntiRaid.antiraid_on.checks and AntiRaid.antiraid_unlock.checks)

    async def test_disabled_and_missing_permissions_do_not_enable(self):
        self.guild.me.guild_permissions.kick_members = False
        await AntiRaid.antiraid_on.callback(self.cog, self.ctx)
        self.assertEqual((await self.cog.config(9))[0], 0)
        member = SimpleNamespace(guild=self.guild, kick=AsyncMock())
        await self.cog.on_member_join(member)
        member.kick.assert_not_awaited()

    async def test_simultaneous_joins_only_start_one_lockdown(self):
        await self.cog.set_config(9, 'threshold', 1)
        await AntiRaid.antiraid_on.callback(self.cog, self.ctx)
        first = SimpleNamespace(guild=self.guild, kick=AsyncMock())
        second = SimpleNamespace(guild=self.guild, kick=AsyncMock())
        await asyncio.gather(self.cog.on_member_join(first), self.cog.on_member_join(second))
        self.guild.owner.send.assert_awaited_once()
        self.channels[0].set_permissions.assert_awaited_once()
        first.kick.assert_awaited_once()
        second.kick.assert_awaited_once()

    async def test_restart_restores_saved_lockdown(self):
        await self.cog.set_config(9, 'threshold', 1)
        await AntiRaid.antiraid_on.callback(self.cog, self.ctx)
        await self.cog.on_member_join(SimpleNamespace(guild=self.guild, kick=AsyncMock()))
        await self.cog.set_config(9, 'locked_until', 1)
        await self.cog.restore_loop.coro(self.cog)
        self.assertEqual([c.value for c in self.channels], [None, False, True])
        self.assertEqual((await self.cog.config(9))[4], 0)
