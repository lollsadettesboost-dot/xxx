import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.guildcontrols import GuildControls


class GuildControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_validate_and_map_enums(self):
        ctx = SimpleNamespace(guild=SimpleNamespace(edit=AsyncMock()), author='Admin', send=AsyncMock())
        cog = GuildControls(None)
        await GuildControls.verification.callback(cog, ctx, 'invalid')
        ctx.guild.edit.assert_not_awaited()
        await GuildControls.verification.callback(cog, ctx, 'highest')
        self.assertEqual(ctx.guild.edit.await_args.kwargs['verification_level'], discord.VerificationLevel.highest)
        await GuildControls.contentfilter.callback(cog, ctx, 'members')
        self.assertEqual(ctx.guild.edit.await_args.kwargs['explicit_content_filter'], discord.ContentFilter.no_role)

    async def test_schedule_does_not_expose_hidden_channels(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        visible = SimpleNamespace(name='Public', start_time=now, channel_id=None, channel=None)
        hidden = SimpleNamespace(name='Secret', start_time=now, channel_id=2,
                                 channel=SimpleNamespace(permissions_for=lambda author: discord.Permissions.none()))
        ctx = SimpleNamespace(guild=SimpleNamespace(fetch_scheduled_events=AsyncMock(return_value=[visible, hidden])), author=object(), send=AsyncMock())
        await GuildControls.schedule.callback(GuildControls(None), ctx)
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Public', output)
        self.assertNotIn('Secret', output)
