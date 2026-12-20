import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.sourcegames import SourceGames, TicTacToe


class SourceGameTests(unittest.IsolatedAsyncioTestCase):
    async def test_tictactoe_enforces_turns_and_finds_winner(self):
        game = TicTacToe(1, 2)
        async def click(user, pos):
            rows = game.children[0].children[1:]
            button = rows[pos // 3].children[pos % 3]
            interaction = SimpleNamespace(user=SimpleNamespace(id=user), response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
            await button.callback(interaction)
            return interaction
        rejected = await click(2, 0)
        rejected.response.send_message.assert_awaited_once()
        self.assertEqual(game.board, [None] * 9)
        for user, pos in ((1, 0), (2, 3), (1, 1), (2, 4), (1, 2)):
            await click(user, pos)
        self.assertEqual(game.board[:3], ['X', 'X', 'X'])
        self.assertTrue(game.is_finished())
        self.assertIn('wins', str(game.to_components()))

    async def test_guess_correct_once_and_cleanup(self):
        bot = SimpleNamespace(wait_for=AsyncMock(return_value=SimpleNamespace(content='42')))
        ctx = SimpleNamespace(channel=SimpleNamespace(id=1), author=SimpleNamespace(id=2), send=AsyncMock())
        cog = SourceGames(bot)
        with patch('cogs.sourcegames.random.randint', return_value=42):
            await SourceGames.numberguess.callback(cog, ctx)
        self.assertEqual(ctx.send.await_count, 2)
        self.assertFalse(cog.active_guesses)
