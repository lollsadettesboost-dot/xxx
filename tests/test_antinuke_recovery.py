import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.security import Security
from utils import db


class AntiNukeRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(user=SimpleNamespace(id=99), fetch_webhook=AsyncMock())
        self.cog = Security(self.bot)
        await self.cog.cog_load()
        await db.execute('INSERT INTO antinuke (guild_id,enabled,punishment) VALUES (?,?,?)', 1, 1, 'ban')
        self.owner = SimpleNamespace(id=10, send=AsyncMock())
        self.actor = SimpleNamespace(id=3)
        self.resource = SimpleNamespace(id=100, delete=AsyncMock(), clone=AsyncMock())
        self.guild = SimpleNamespace(id=1, owner_id=10, owner=self.owner, fetch_channel=AsyncMock(return_value=self.resource), unban=AsyncMock(),
                                     me=SimpleNamespace(guild_permissions=SimpleNamespace(view_audit_log=True)))
        self.resource.guild = self.guild
        self.ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        self.entry = SimpleNamespace(guild=self.guild, target=self.resource, user=self.actor,
                                     created_at=discord.utils.utcnow(), action=discord.AuditLogAction.channel_create)

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_recovery_is_opt_in_and_trusted_users_are_not_undone(self):
        await self.cog.recover_created(self.entry)
        self.resource.delete.assert_not_awaited()
        await Security.an_recovery.callback(self.cog, self.ctx, 'on')
        await db.execute('INSERT INTO whitelist VALUES (?,?)', 1, 3)
        await self.cog.recover_created(self.entry)
        self.resource.delete.assert_not_awaited()
        await db.execute('DELETE FROM whitelist WHERE guild_id=? AND user_id=?', 1, 3)
        await self.cog.recover_created(self.entry)
        self.resource.delete.assert_awaited_once()
        self.owner.send.assert_awaited_once()

    async def test_referenced_resource_is_not_deleted(self):
        await Security.an_recovery.callback(self.cog, self.ctx, 'on')
        await db.execute('CREATE TABLE recovery_reference (guild_id INTEGER, channel_id INTEGER)')
        await db.execute('INSERT INTO recovery_reference VALUES (?,?)', 1, 100)
        await self.cog.recover_created(self.entry)
        self.resource.delete.assert_not_awaited()
        self.assertIn('skipped', self.owner.send.await_args.args[0])

    async def test_deleted_channel_recreated_only_for_untrusted_actor(self):
        await Security.an_recovery.callback(self.cog, self.ctx, 'on')
        self.bot.user.name = 'liability'
        self.cog.punish = AsyncMock()
        self.entry.action = discord.AuditLogAction.channel_delete
        async def audit_logs(**kwargs):
            yield self.entry
        self.guild.audit_logs = audit_logs
        await self.cog.recover_deleted(self.resource, discord.AuditLogAction.channel_delete)
        self.resource.clone.assert_awaited_once()
        self.assertIn('new ID', self.owner.send.await_args.args[0])

    async def test_deletion_recovery_waits_for_the_configured_threshold(self):
        await Security.an_recovery.callback(self.cog, self.ctx, 'on')
        await Security.an_threshold.callback(self.cog, self.ctx, 2)
        self.bot.user.name = 'liability'
        self.cog.punish = AsyncMock()
        self.entry.action = discord.AuditLogAction.channel_delete
        self.entry.id = 2001
        async def audit_logs(**kwargs):
            yield self.entry
        self.guild.audit_logs = audit_logs
        await self.cog.recover_deleted(self.resource, discord.AuditLogAction.channel_delete)
        self.resource.clone.assert_not_awaited()
        self.entry.id = 2002
        await self.cog.recover_deleted(self.resource, discord.AuditLogAction.channel_delete)
        self.resource.clone.assert_awaited_once()
        self.cog.punish.assert_awaited_once()

    async def test_previously_informational_settings_do_not_silently_change_protection(self):
        await db.execute('INSERT INTO antinuke_source_options (guild_id,threshold) VALUES (?,?)', 1, 7)
        await db.execute('INSERT INTO antinuke_source_modules VALUES (?,?,?)', 1, 'ban', 0)
        self.assertTrue(await self.cog.module_enabled(1, 'ban'))
        self.assertTrue(await self.cog.should_trigger(1, 3, 'ban', 1))

    async def test_new_threshold_and_module_settings_are_enforced(self):
        await Security.an_threshold.callback(self.cog, self.ctx, 3)
        await Security.an_module.callback(self.cog, self.ctx, 'ban', 'off')
        self.assertFalse(await self.cog.should_trigger(1, 3, 'ban', 1))
        await Security.an_module.callback(self.cog, self.ctx, 'ban', 'on')
        self.assertFalse(await self.cog.should_trigger(1, 3, 'ban', 1))
        self.assertFalse(await self.cog.should_trigger(1, 3, 'ban', 2))
        self.assertTrue(await self.cog.should_trigger(1, 3, 'ban', 3))
        self.assertFalse(await self.cog.should_trigger(1, 3, 'ban', 3))

    async def test_real_audit_handler_respects_threshold_and_disabled_module(self):
        self.bot.user.name = 'liability'
        self.cog.punish = AsyncMock()
        await Security.an_threshold.callback(self.cog, self.ctx, 2)
        self.entry.action = discord.AuditLogAction.ban
        self.entry.id = 1001
        await self.cog.on_audit_log_entry_create(self.entry)
        self.cog.punish.assert_not_awaited()
        self.entry.id = 1002
        await self.cog.on_audit_log_entry_create(self.entry)
        self.cog.punish.assert_awaited_once()
        await Security.an_module.callback(self.cog, self.ctx, 'ban', 'off')
        self.entry.id = 1003
        await self.cog.on_audit_log_entry_create(self.entry)
        self.cog.punish.assert_awaited_once()

    async def test_extra_prune_monitor_is_opt_in(self):
        self.cog.punish = AsyncMock()
        self.entry.action = discord.AuditLogAction.member_prune
        await self.cog.monitor_extra_audit(self.entry)
        self.cog.punish.assert_not_awaited()
        await Security.an_module.callback(self.cog, self.ctx, 'prune', 'on')
        await self.cog.monitor_extra_audit(self.entry)
        self.cog.punish.assert_awaited_once()

    async def test_dangerous_role_monitor_verifies_audit_actor_before_recovery(self):
        class Role:
            def __init__(self, ident, position, dangerous=False):
                self.id, self.position, self.managed = ident, position, False
                self.permissions = discord.Permissions(administrator=dangerous)
            def __lt__(self, other):
                return self.position < other.position
        base, risky, bot_role = Role(1, 0), Role(2, 1, True), Role(99, 10)
        self.guild.me = SimpleNamespace(top_role=bot_role, guild_permissions=SimpleNamespace(view_audit_log=True))
        after = SimpleNamespace(id=20, guild=self.guild, roles=[base, risky], top_role=risky, remove_roles=AsyncMock())
        before = SimpleNamespace(roles=[base])
        entry = SimpleNamespace(target=after, user=self.actor, created_at=discord.utils.utcnow(), after=SimpleNamespace(roles=[risky]))
        async def audit_logs(**kwargs):
            yield entry
        self.guild.audit_logs = audit_logs
        self.cog.punish = AsyncMock()
        await Security.an_module.callback(self.cog, self.ctx, 'dangerousRole', 'on')
        await Security.an_recovery.callback(self.cog, self.ctx, 'on')
        await self.cog.monitor_dangerous_role(before, after)
        after.remove_roles.assert_awaited_once_with(risky, reason='AntiNuke recovery')
        self.cog.punish.assert_awaited_once()
        after.remove_roles.reset_mock()
        self.cog.punish.reset_mock()
        await db.execute('INSERT INTO whitelist VALUES (?,?)', 1, 3)
        await self.cog.monitor_dangerous_role(before, after)
        after.remove_roles.assert_not_awaited()
        self.cog.punish.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
