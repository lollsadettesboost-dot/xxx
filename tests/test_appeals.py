import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.appeals import Appeals
from cogs.errors import Errors
from discord.ext import commands


class AppealTests(unittest.IsolatedAsyncioTestCase):
    async def test_banned_user_can_appeal_via_server_id_in_dm(self):
        owner = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(name='Server', owner=owner, owner_id=5)
        bot = SimpleNamespace(get_guild=lambda gid: guild if gid == 42 else None)
        ctx = SimpleNamespace(guild=None, author=SimpleNamespace(id=3), send=AsyncMock())
        await Appeals.appeal.callback(Appeals(bot), ctx, text='42 Please review')
        owner.send.assert_awaited_once()
        self.assertIn('Please review', str(owner.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(owner.send.await_args.kwargs['allowed_mentions'].everyone)
        ctx.send.assert_awaited_once()

    async def test_unknown_server_never_sends_message(self):
        bot = SimpleNamespace(get_guild=lambda gid: None)
        ctx = SimpleNamespace(guild=None, author=SimpleNamespace(id=3), send=AsyncMock())
        await Appeals.appeal.callback(Appeals(bot), ctx, text='42 Please review')
        self.assertIn('not found', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_cooldown_has_actionable_response(self):
        ctx = SimpleNamespace(cog=None, send=AsyncMock())
        err = commands.CommandOnCooldown(commands.Cooldown(1, 60), 9.1, commands.BucketType.user)
        await Errors(None).on_command_error(ctx, err)
        self.assertIn('10 seconds', str(ctx.send.await_args.kwargs['view'].to_components()))
