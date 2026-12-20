import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.inactivecontrols import InactiveControls


class Role:
    def __init__(self, ident, position):
        self.id, self.position, self.name, self.managed = ident, position, str(ident), False
    def __lt__(self, other):
        return self.position < other.position
    def is_default(self):
        return False


class InactiveControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.required = Role(1, 1)
        self.actor = SimpleNamespace(id=10, top_role=Role(10, 8), guild_permissions=SimpleNamespace(kick_members=True, manage_roles=True))
        self.member = SimpleNamespace(id=20, top_role=Role(20, 1), roles=[], bot=False, kick=AsyncMock(), add_roles=AsyncMock())
        self.me = SimpleNamespace(id=30, top_role=Role(30, 10), guild_permissions=SimpleNamespace(kick_members=True, manage_roles=True))
        self.roles = {1: self.required}
        self.guild = SimpleNamespace(id=100, owner_id=101, chunked=True, members=[self.member], me=self.me,
                                     get_role=lambda rid: self.roles.get(rid),
                                     get_member=lambda uid: self.actor if uid == 10 else None,
                                     fetch_roles=AsyncMock(side_effect=lambda: list(self.roles.values())),
                                     fetch_member=AsyncMock(return_value=self.member))
        self.ctx = SimpleNamespace(guild=self.guild, author=self.actor, send=AsyncMock())
        self.cog = InactiveControls(SimpleNamespace(owner_id=999, owner_ids={999}))
        self.confirm = None
        async def capture(ctx, question, label, callback, **kwargs):
            self.confirm = callback
        self.capture = capture
        self.interaction = SimpleNamespace(user=self.actor, guild=self.guild,
                                           response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                           followup=SimpleNamespace(send=AsyncMock()))

    async def test_deleted_required_role_cancels_kick(self):
        with patch('cogs.inactivecontrols.send_confirm', self.capture):
            await InactiveControls.remove.callback(self.cog, self.ctx, [self.required])
        self.roles.clear()
        await self.confirm(self.interaction)
        self.member.kick.assert_not_awaited()
        self.interaction.response.send_message.assert_awaited_once()

    async def test_member_gaining_role_after_preview_is_skipped(self):
        with patch('cogs.inactivecontrols.send_confirm', self.capture):
            await InactiveControls.remove.callback(self.cog, self.ctx, [self.required])
        self.member.roles.append(self.required)
        await self.confirm(self.interaction)
        self.member.kick.assert_not_awaited()
        self.interaction.followup.send.assert_awaited_once()

    async def test_kick_confirmation_can_run_only_once(self):
        with patch('cogs.inactivecontrols.send_confirm', self.capture), patch('cogs.inactivecontrols.asyncio.sleep', AsyncMock()):
            await InactiveControls.remove.callback(self.cog, self.ctx, [self.required])
            await self.confirm(self.interaction)
            await self.confirm(self.interaction)
        self.member.kick.assert_awaited_once()
        self.interaction.response.send_message.assert_awaited_once()

    async def test_assignment_rechecks_role_hierarchy_at_confirmation(self):
        target_role = Role(2, 3)
        self.roles[2] = target_role
        async def convert(converter, ctx, token):
            return {'target': target_role, 'required': self.required}[token]
        with patch('cogs.inactivecontrols.send_confirm', self.capture), patch('discord.ext.commands.RoleConverter.convert', convert):
            await InactiveControls.assign_inactive.callback(self.cog, self.ctx, specification='target | required')
        self.actor.top_role.position = 2
        await self.confirm(self.interaction)
        self.member.add_roles.assert_not_awaited()
        self.interaction.response.send_message.assert_awaited_once()
