import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext.commands.view import StringView
from cogs.voicecontrols import VoiceControls


class VoiceControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_preserves_other_overwrites(self):
        overwrite = discord.PermissionOverwrite(view_channel=True, connect=True)
        channel = SimpleNamespace(overwrites_for=lambda role: overwrite, set_permissions=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(default_role=object()), author=SimpleNamespace(voice=None), send=AsyncMock())
        cog = VoiceControls(None)
        await cog.lock(ctx, channel, True)
        self.assertFalse(overwrite.connect)
        self.assertTrue(overwrite.view_channel)
        await cog.lock(ctx, channel, False)
        self.assertIsNone(overwrite.connect)
        self.assertTrue(overwrite.view_channel)

    async def test_voice_limit_and_bitrate_are_validated(self):
        channel = SimpleNamespace(edit=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(bitrate_limit=96000), author=SimpleNamespace(voice=None), send=AsyncMock())
        cog = VoiceControls(None)
        await VoiceControls.vclimit.callback(cog, ctx, channel, 100)
        await VoiceControls.setbitrate.callback(cog, ctx, channel, 100)
        channel.edit.assert_not_awaited()
        await VoiceControls.vclimit.callback(cog, ctx, channel, 10)
        self.assertEqual(channel.edit.await_args.kwargs['user_limit'], 10)

    async def test_optional_voice_channel_does_not_consume_the_value(self):
        ctx = SimpleNamespace(view=StringView('10'), message=SimpleNamespace(attachments=[]),
                              guild=SimpleNamespace(voice_channels=[]), bot=None)
        await VoiceControls.vclimit._parse_arguments(ctx)
        self.assertEqual(ctx.args[1:], [None, 10])
