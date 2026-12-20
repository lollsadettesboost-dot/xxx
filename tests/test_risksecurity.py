import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.risksecurity import RiskSecurity
from cogs.security import Security
from cogs.sourcefilter import SourceFilter
from utils import db


class Role:
    def __init__(self, ident, position, flags=0):
        self.id, self.position = ident, position
        self.managed = False
        self.permissions = discord.Permissions(flags)
        self.edit = AsyncMock(side_effect=self.update)

    async def update(self, *, permissions, reason):
        self.permissions = permissions

    def __lt__(self, other):
        return self.position < other.position

    def __ge__(self, other):
        return self.position >= other.position

    def is_default(self):
        return False


class RiskSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = RiskSecurity()
        await self.cog.cog_load()
        self.base, self.target = Role(1, 0), Role(2, 1)
        self.me = SimpleNamespace(id=99, top_role=Role(99, 10), guild_permissions=SimpleNamespace(manage_roles=True, kick_members=True, ban_members=True))
        self.guild = SimpleNamespace(id=10, owner_id=100, me=self.me)
        self.member = SimpleNamespace(id=3, guild=self.guild, roles=[self.base, self.target], top_role=self.target,
                                      remove_roles=AsyncMock(), kick=AsyncMock(), ban=AsyncMock())
        self.before = SimpleNamespace(roles=[self.base])

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_risky_role_is_removed_and_exemptions_are_separate_from_antinuke(self):
        await db.execute('INSERT INTO risk_roles VALUES (?,?)', 10, 2)
        await self.cog.on_member_update(self.before, self.member)
        self.member.remove_roles.assert_awaited_once()
        await db.execute('INSERT INTO risk_exemptions VALUES (?,?,?)', 10, 3, 'user')
        self.member.remove_roles.reset_mock()
        await self.cog.on_member_update(self.before, self.member)
        self.member.remove_roles.assert_not_awaited()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', 10, 3))

    async def test_source_whitelist_shortcuts_keep_original_antinuke_separate(self):
        filter_cog = SourceFilter(None)
        await filter_cog.cog_load()
        bot = SimpleNamespace(get_cog=lambda name: {'RiskSecurity': self.cog, 'SourceFilter': filter_cog}.get(name))
        security = Security(bot)
        channel = SimpleNamespace(id=55)
        self.guild.get_role = lambda _: None
        self.guild.get_channel = lambda ident: channel if ident == 55 else None
        ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        await Security.risk_add_user.callback(security, ctx, self.member)
        await Security.filter_add_channel.callback(security, ctx, channel)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM risk_exemptions WHERE guild_id=? AND target_id=? AND kind=?', 10, 3, 'user'))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', 10, 3))
        self.assertIn(55, filter_cog.config(10)['channels'])
        await Security.risk_view_users.callback(security, ctx)
        self.assertIn('do not change the AntiNuke', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.assertTrue(Security.risk_add_user.checks and Security.filter_add_channel.checks)

    async def test_configured_kick_and_bot_hierarchy(self):
        await db.execute('INSERT INTO risk_roles VALUES (?,?)', 10, 2)
        await db.execute('INSERT INTO risk_config (guild_id, action) VALUES (?,?)', 10, 'kick')
        await self.cog.on_member_update(self.before, self.member)
        self.member.kick.assert_awaited_once()
        self.member.kick.reset_mock()
        self.member.top_role = Role(20, 11)
        await self.cog.on_member_update(self.before, self.member)
        self.member.kick.assert_not_awaited()

    async def test_failed_kick_falls_back_to_removing_role(self):
        await db.execute('INSERT INTO risk_roles VALUES (?,?)', 10, 2)
        await db.execute('INSERT INTO risk_config (guild_id, action) VALUES (?,?)', 10, 'kick')
        self.member.kick.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        with self.assertLogs(level='ERROR'):
            await self.cog.on_member_update(self.before, self.member)
        self.member.remove_roles.assert_awaited_once()

    async def test_permission_change_removes_only_monitored_new_flags(self):
        await db.execute('INSERT INTO risk_config (guild_id,permissions) VALUES (?,?)', 10, json.dumps(['ban_members']))
        old = Role(2, 1, discord.Permissions.VALID_FLAGS['send_messages'])
        latest = Role(2, 1, old.permissions.value | discord.Permissions.VALID_FLAGS['ban_members'])
        old.guild = latest.guild = self.guild
        self.guild.fetch_roles = AsyncMock(return_value=[latest])
        await self.cog.on_guild_role_update(old, latest)
        self.assertTrue(latest.permissions.send_messages)
        self.assertFalse(latest.permissions.ban_members)

    async def test_concurrent_role_updates_do_not_restore_removed_permissions(self):
        await db.execute('INSERT INTO risk_config (guild_id,permissions) VALUES (?,?)', 10, json.dumps(['ban_members', 'manage_roles']))
        ban, manage = (discord.Permissions.VALID_FLAGS[name] for name in ('ban_members', 'manage_roles'))
        old = Role(2, 1, 0)
        event_ban, event_manage, latest = Role(2, 1, ban), Role(2, 1, manage), Role(2, 1, ban | manage)
        for role in (old, event_ban, event_manage, latest):
            role.guild = self.guild
        self.guild.fetch_roles = AsyncMock(return_value=[latest])
        await asyncio.gather(self.cog.on_guild_role_update(old, event_ban), self.cog.on_guild_role_update(old, event_manage))
        self.assertEqual(latest.permissions.value & (ban | manage), 0)
