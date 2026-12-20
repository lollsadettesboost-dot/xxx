import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.perks import Perks, boosting
from utils import db


class Role:
    def __init__(self, ident, pos, managed=False):
        self.id, self.position, self.managed = ident, pos, managed
    def __lt__(self, other):
        return self.position < other.position
    def __ge__(self, other):
        return self.position >= other.position
    def is_default(self):
        return False


class PerksTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.booster, self.custom, self.access, self.denied = Role(11, 1, True), Role(12, 2), Role(21, 2), Role(22, 3)
        def guild(ident, roles):
            return SimpleNamespace(id=ident, owner_id=999, me=SimpleNamespace(id=888, top_role=Role(1000, 10),
                                    guild_permissions=SimpleNamespace(manage_roles=True)), get_role=lambda rid: roles.get(rid),
                                   get_channel=lambda _: None, fetch_member=AsyncMock())
        self.source = guild(1, {11: self.booster, 12: self.custom})
        self.target = guild(2, {21: self.access, 22: self.denied})
        self.source_member = SimpleNamespace(id=4, guild=self.source, roles=[self.custom], top_role=self.custom,
                                             bot=False, premium_since=None, mention='<@4>', send=AsyncMock(),
                                             add_roles=AsyncMock(), remove_roles=AsyncMock())
        self.target_member = SimpleNamespace(id=4, guild=self.target, roles=[self.access], top_role=self.access,
                                             bot=False, add_roles=AsyncMock(), remove_roles=AsyncMock())
        self.source.fetch_member.return_value = self.source_member
        self.target.fetch_member.return_value = self.target_member
        self.bot = SimpleNamespace(get_guild=lambda ident: {1: self.source, 2: self.target}.get(ident), is_owner=AsyncMock(return_value=True))
        self.cog = Perks(self.bot)
        await self.cog.cog_load()
        await db.execute('INSERT INTO perks_settings (id,enabled,source_id,target_id,discord_role,custom_role,access_role,denied_role) VALUES (1,1,1,2,11,12,21,22)')

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_custom_role_alone_is_not_a_real_boost(self):
        self.assertFalse(boosting(self.source_member, self.booster.id))
        self.source_member.premium_since = True
        self.assertTrue(boosting(self.source_member, self.booster.id))

    async def test_unboost_removes_access_and_custom_role(self):
        before = SimpleNamespace(roles=[self.booster, self.custom], premium_since=True)
        with patch('cogs.perks.asyncio.sleep', AsyncMock()):
            await self.cog.on_member_update(before, self.source_member)
        self.source_member.remove_roles.assert_awaited_once_with(self.custom, reason='Perks boost synchronization')
        self.target_member.remove_roles.assert_awaited_once_with(self.access, reason='Perks boost synchronization')
        self.target_member.add_roles.assert_awaited_once_with(self.denied, reason='Perks boost synchronization')
        self.source_member.send.assert_awaited_once()

    async def test_source_fetch_error_never_denies_access(self):
        self.source.fetch_member.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        ok, found = await self.cog.reconcile(await self.cog.config(), 4)
        self.assertFalse(ok)
        self.assertFalse(found)
        self.target_member.remove_roles.assert_not_awaited()
        self.target_member.add_roles.assert_not_awaited()

    async def test_leaving_source_revokes_access(self):
        self.source.fetch_member.side_effect = discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'not found')
        await self.cog.on_member_remove(self.source_member)
        self.target_member.remove_roles.assert_awaited_once_with(self.access, reason='Perks boost synchronization')
        self.target_member.add_roles.assert_awaited_once_with(self.denied, reason='Perks boost synchronization')

    async def test_manual_removal_is_scoped_to_source_and_role(self):
        await db.execute('INSERT INTO perks_manual_removals VALUES (?,?,?)', 9, 99, 4)
        self.source_member.roles = [self.booster]
        self.source_member.premium_since = True
        before = SimpleNamespace(roles=[], premium_since=None)
        await self.cog.on_member_update(before, self.source_member)
        self.source_member.add_roles.assert_awaited_once_with(self.custom, reason='Perks boost synchronization')

    async def test_manual_booster_role_removal_is_persisted(self):
        before = SimpleNamespace(roles=[self.booster, self.custom], premium_since=True)
        self.source_member.roles = [self.booster]
        self.source_member.premium_since = True
        await self.cog.on_member_update(before, self.source_member)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM perks_manual_removals WHERE user_id=?', 4))
        self.source_member.add_roles.assert_not_awaited()

    async def test_configuration_commands_are_owner_only(self):
        self.assertTrue(Perks.perks.checks)
        self.assertTrue(Perks.setmsg.checks)
        self.assertTrue(Perks.checkall.checks)
