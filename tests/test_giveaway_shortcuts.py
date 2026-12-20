import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.giveaways import Giveaways


class GiveawayShortcutTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_and_source_start_syntax(self):
        cog = SimpleNamespace(g_start=AsyncMock())
        ctx = SimpleNamespace()
        await Giveaways.gstart.callback(cog, ctx, '1h', details='3 prize boxes')
        cog.g_start.assert_awaited_with(ctx, '1h', 3, prize='prize boxes')
        await Giveaways.gstart.callback(cog, ctx, '1h', details='prize boxes')
        cog.g_start.assert_awaited_with(ctx, '1h', 1, prize='prize boxes')
        self.assertIn('gcreate', Giveaways.gstart.aliases)
        self.assertTrue(Giveaways.gstart.checks and Giveaways.gend.checks and Giveaways.greroll.checks)

    async def test_end_and_reroll_call_existing_handlers(self):
        cog = SimpleNamespace(g_end=AsyncMock(), g_reroll=AsyncMock())
        ctx = SimpleNamespace()
        await Giveaways.gend.callback(cog, ctx, 12)
        await Giveaways.greroll.callback(cog, ctx, 12)
        cog.g_end.assert_awaited_once_with(ctx, 12)
        cog.g_reroll.assert_awaited_once_with(ctx, 12)
