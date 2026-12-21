import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.moderation import Moderation, RoleInfoView


class RoleInfoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = SimpleNamespace(id=42)
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1, roles=[1, 2, 3, 4, 5]), author=self.author, send=AsyncMock())
        self.role = SimpleNamespace(name='Support', id=999, colour=discord.Colour(0x123456),
                                    mention='<@&999>',
                                    created_at=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc),
                                    guild=SimpleNamespace(chunked=True), display_icon=None, members=[1, 2],
                                    position=4, mentionable=False, hoist=True,
                                    permissions=discord.Permissions(view_channel=True, manage_guild=True))

    async def test_role_details_are_accurate_and_permissions_expand(self):
        await Moderation.roledetails.callback(Moderation(SimpleNamespace()), self.ctx, role=self.role)
        sent = self.ctx.send.await_args.kwargs
        view = sent['view']
        self.assertIsInstance(view, RoleInfoView)
        text = str(view.to_components())
        for expected in ('Support', '`999`', '2 permissions enabled', 'Position `4`', 'Mentionable** No'):
            self.assertIn(expected, text)
        self.assertEqual(view.to_components()[0]['accent_color'], 0x123456)
        self.assertFalse(sent['allowed_mentions'].everyone)
        interaction = SimpleNamespace(user=self.author, guild_id=1,
                                      response=SimpleNamespace(edit_message=AsyncMock()))
        self.assertTrue(await view.interaction_check(interaction))
        control = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button))
        await control.callback(interaction)
        self.assertIn('Manage Guild', str(interaction.response.edit_message.await_args.kwargs['view'].to_components()))

    async def test_roleinfo_matches_compact_capture(self):
        await Moderation.roleinfo.callback(Moderation(SimpleNamespace()), self.ctx, role=self.role)
        sent = self.ctx.send.await_args.kwargs
        text = str(sent['view'].to_components())
        for expected in ('<@&999>', '`#123456`', '**Position** `4` of `5`', '**Created**', '-# ID `999`'):
            self.assertIn(expected, text)
        self.assertFalse(any(isinstance(item, discord.ui.Button) for item in sent['view'].walk_children()))
        self.assertFalse(sent['allowed_mentions'].roles)

    async def test_controls_reject_other_users_and_servers(self):
        view = RoleInfoView(self.ctx, self.role)
        interaction = SimpleNamespace(user=SimpleNamespace(id=8), guild_id=1,
                                      response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        interaction.user, interaction.guild_id = self.author, 2
        self.assertFalse(await view.interaction_check(interaction))
        self.assertEqual(interaction.response.send_message.await_count, 2)

    async def test_incomplete_member_cache_is_labelled(self):
        self.role.guild.chunked = False
        self.assertIn('2** cached members', str(RoleInfoView(self.ctx, self.role).to_components()))
