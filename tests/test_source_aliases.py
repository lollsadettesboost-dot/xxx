import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.moderation import Moderation
from cogs.tickets import Tickets


class SourceAliasTests(unittest.IsolatedAsyncioTestCase):
    async def test_moderation_aliases_preserve_existing_commands(self):
        self.assertIn('nickname', Moderation.nick.aliases)
        self.assertIn('ri', Moderation.roleinfo.aliases)
        self.assertTrue({'es', 'esnipe'} <= set(Moderation.editsnipe.aliases))
        self.assertIn('giverole', Moderation.ar.aliases)
        self.assertIn('takerole', Moderation.rr.aliases)

    async def test_ticket_shortcut_uses_existing_close_handler(self):
        cog = Tickets(SimpleNamespace())
        ctx = SimpleNamespace(invoke=AsyncMock())
        await Tickets.ticket_close_shortcut.callback(cog, ctx)
        ctx.invoke.assert_awaited_once_with(cog.t_close)
        self.assertTrue(Tickets.ticket_close_shortcut.checks)
