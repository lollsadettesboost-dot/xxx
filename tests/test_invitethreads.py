import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
from cogs.invitethreads import InviteThreads


class InviteThreadTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_only_invites_from_current_server(self):
        invite = SimpleNamespace(code='here', delete=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(invites=AsyncMock(return_value=[invite])), author='Moderator', send=AsyncMock())
        cog = InviteThreads(None)
        await InviteThreads.deleteinvite.callback(cog, ctx, 'https://discord.gg/elsewhere')
        invite.delete.assert_not_awaited()
        await InviteThreads.deleteinvite.callback(cog, ctx, 'https://discord.gg/here')
        invite.delete.assert_awaited_once()

    async def test_invite_range_and_thread_permissions(self):
        ctx = SimpleNamespace(channel=SimpleNamespace(create_invite=AsyncMock()), send=AsyncMock())
        await InviteThreads.createinvite.callback(InviteThreads(None), ctx, -1, 0)
        ctx.channel.create_invite.assert_not_awaited()
        for command in (InviteThreads.thread_close, InviteThreads.thread_open, InviteThreads.thread_lock,
                        InviteThreads.thread_unlock, InviteThreads.thread_rename, InviteThreads.thread_add, InviteThreads.thread_remove):
            self.assertTrue(command.checks)

    async def test_firstmessage_does_not_leak_restricted_channel(self):
        denied = discord.Permissions.none()
        channel = SimpleNamespace(permissions_for=lambda member: denied, history=AsyncMock())
        ctx = SimpleNamespace(author=object(), guild=SimpleNamespace(me=object()), channel=channel, send=AsyncMock())
        await InviteThreads.firstmessage.callback(InviteThreads(None), ctx, channel)
        channel.history.assert_not_called()
        ctx.send.assert_awaited_once()
