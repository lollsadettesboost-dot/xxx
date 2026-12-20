import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.bulkchannels import BulkChannels


class BulkChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_and_unlock_preserve_other_overwrites(self):
        overwrite = discord.PermissionOverwrite(view_channel=False, send_messages=None)
        channel = SimpleNamespace(overwrites_for=lambda role: overwrite, set_permissions=AsyncMock())
        role = object()
        ctx = SimpleNamespace(guild=SimpleNamespace(text_channels=[channel], default_role=role), author='Admin', send=AsyncMock())
        cog = BulkChannels()
        await cog.permissions(ctx, 'send_messages', False, 'Test')
        self.assertFalse(overwrite.send_messages)
        self.assertFalse(overwrite.view_channel)
        self.assertIn('Test', channel.set_permissions.await_args.kwargs['reason'])
        await cog.permissions(ctx, 'send_messages', None)
        self.assertIsNone(overwrite.send_messages)
        self.assertFalse(overwrite.view_channel)
        self.assertTrue(BulkChannels.lockall.checks and BulkChannels.unlockall.checks)

    async def test_slowmode_rejects_out_of_range(self):
        ctx = SimpleNamespace(send=AsyncMock())
        await BulkChannels.slowmodeall.callback(BulkChannels(), ctx, 21601)
        self.assertIn('21,600', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_role_visibility_clears_only_requested_overwrites(self):
        allow = discord.PermissionOverwrite(view_channel=True, send_messages=False)
        deny = discord.PermissionOverwrite(view_channel=False, send_messages=False)
        first = SimpleNamespace(overwrites_for=lambda role: allow, set_permissions=AsyncMock())
        second = SimpleNamespace(overwrites_for=lambda role: deny, set_permissions=AsyncMock())
        role = SimpleNamespace(is_default=lambda: True)
        ctx = SimpleNamespace(guild=SimpleNamespace(channels=[first, second]), author='Admin', send=AsyncMock())
        cog = BulkChannels()
        await cog.role_visibility(ctx, role, True)
        self.assertIsNone(allow.view_channel)
        self.assertFalse(deny.view_channel)
        second.set_permissions.assert_not_awaited()
        await cog.role_visibility(ctx, role, False)
        self.assertIsNone(deny.view_channel)
        self.assertFalse(deny.send_messages)
