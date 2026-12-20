import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.jailsetup import JailSetup


class JailSetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_role_and_channels_are_reused_and_other_bits_kept(self):
        role = SimpleNamespace(name='Jailed', mention='<@&1>', permissions=discord.Permissions.none())
        original = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        jail = SimpleNamespace(id=2, name='jail', mention='<#2>')
        log = SimpleNamespace(id=3, name='jail-log', mention='<#3>', overwrites_for=lambda role: original, set_permissions=AsyncMock())
        other = SimpleNamespace(id=4, name='chat', mention='<#4>', overwrites_for=lambda role: original, set_permissions=AsyncMock())
        guild = SimpleNamespace(roles=[role], text_channels=[jail, log, other], create_role=AsyncMock(), create_text_channel=AsyncMock())
        ctx = SimpleNamespace(guild=guild, author='Admin', send=AsyncMock())
        await JailSetup.setup_jail.callback(JailSetup(), ctx)
        guild.create_role.assert_not_awaited()
        guild.create_text_channel.assert_not_awaited()
        self.assertTrue(original.view_channel)
        self.assertFalse(original.send_messages)
        self.assertFalse(original.add_reactions)
        other.set_permissions.assert_awaited_once()
        self.assertIn('does not hide', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_existing_admin_role_is_rejected(self):
        role = SimpleNamespace(name='Jailed', permissions=discord.Permissions(administrator=True))
        guild = SimpleNamespace(roles=[role], create_text_channel=AsyncMock())
        ctx = SimpleNamespace(guild=guild, author='Admin', send=AsyncMock())
        await JailSetup.setup_jail.callback(JailSetup(), ctx)
        guild.create_text_channel.assert_not_awaited()
        self.assertIn('Administrator', str(ctx.send.await_args.kwargs['view'].to_components()))
