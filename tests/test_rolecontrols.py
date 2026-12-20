import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.rolecontrols import RoleControls, can_manage_role


class FakeRole:
    def __init__(self, position, managed=False, default=False):
        self.position = position
        self.managed = managed
        self.default = default
        self.name = 'Test role'
        self.edit = AsyncMock()
    def is_default(self):
        return self.default
    def __lt__(self, other):
        return self.position < other.position
    def __ge__(self, other):
        return self.position >= other.position


class RoleControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_hierarchy_blocks_higher_or_managed_roles(self):
        actor = SimpleNamespace(id=2, top_role=FakeRole(5))
        guild = SimpleNamespace(owner_id=1, me=SimpleNamespace(id=10, top_role=FakeRole(8)))
        ctx = SimpleNamespace(guild=guild, author=actor, send=AsyncMock())
        self.assertTrue(can_manage_role(ctx, FakeRole(4)))
        for role in (FakeRole(5), FakeRole(2, managed=True), FakeRole(0, default=True)):
            self.assertFalse(can_manage_role(ctx, role))
            await RoleControls(None).edit_role(ctx, role, hoist=True)
            role.edit.assert_not_awaited()

    async def test_mass_role_only_counts_successful_eligible_members(self):
        actor = SimpleNamespace(id=2, top_role=FakeRole(5))
        bot = SimpleNamespace(id=10, top_role=FakeRole(8))
        low = SimpleNamespace(id=3, bot=False, top_role=FakeRole(1), roles=[], add_roles=AsyncMock())
        high = SimpleNamespace(id=4, bot=False, top_role=FakeRole(6), roles=[], add_roles=AsyncMock())
        guild = SimpleNamespace(owner_id=1, me=bot, chunked=True, members=[low, high])
        ctx = SimpleNamespace(guild=guild, author=actor, send=AsyncMock())
        await RoleControls(None).mass_role(ctx, 'add', FakeRole(2))
        low.add_roles.assert_awaited_once()
        high.add_roles.assert_not_awaited()
        self.assertIn('1', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_bulk_nickname_skips_higher_members(self):
        actor = SimpleNamespace(id=2, top_role=FakeRole(5))
        bot = SimpleNamespace(id=10, top_role=FakeRole(8))
        low = SimpleNamespace(id=3, bot=False, top_role=FakeRole(1), nick='!Name', name='Name', edit=AsyncMock())
        high = SimpleNamespace(id=4, bot=False, top_role=FakeRole(6), nick='!Other', name='Other', edit=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(owner_id=1, me=bot, chunked=True, members=[low, high]), author=actor, send=AsyncMock())
        await RoleControls(None).mass_nickname(ctx, 'dehoist')
        self.assertEqual(low.edit.await_args.kwargs['nick'], 'Name')
        high.edit.assert_not_awaited()

    async def test_copy_respects_actor_permission_and_overwrite_visibility(self):
        source = FakeRole(2)
        source.id, source.permissions, source.colour, source.hoist, source.mentionable, source.display_icon = 1, discord.Permissions(send_messages=True), discord.Colour.default(), False, False, None
        destination = FakeRole(3)
        destination.id = 2
        actor_perms = discord.Permissions(manage_roles=True, manage_channels=True, view_channel=True, send_messages=True)
        actor = SimpleNamespace(id=2, top_role=FakeRole(5), guild_permissions=actor_perms)
        bot = SimpleNamespace(top_role=FakeRole(8))
        allow = discord.PermissionOverwrite(send_messages=True)
        channel = SimpleNamespace(overwrites={source: allow}, overwrites_for=lambda role: allow,
                                  permissions_for=lambda member: actor_perms, set_permissions=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(owner_id=1, me=bot, channels=[channel]), author=actor, send=AsyncMock())
        with patch('cogs.rolecontrols.commands.RoleConverter.convert', AsyncMock(return_value=destination)):
            await RoleControls(None).copy.callback(RoleControls(None), ctx, source, target='destination')
        channel.set_permissions.assert_awaited_once()
        self.assertIs(channel.set_permissions.await_args.kwargs['overwrite'], allow)
        self.assertEqual(destination.edit.await_count, 2)
        source.permissions = discord.Permissions(administrator=True)
        destination.edit.reset_mock()
        await RoleControls(None).copy.callback(RoleControls(None), ctx, source, target='destination')
        destination.edit.assert_not_awaited()
