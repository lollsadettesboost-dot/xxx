import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.changelog import CHANGES, Changelog, ChangelogView


class ChangelogTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_and_navigation_use_documented_liability_changes(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=5), send=AsyncMock())
        await Changelog.changelog.callback(Changelog(None), ctx)
        view = ctx.send.await_args.kwargs['view']
        self.assertIn('liability', str(view.to_components()))
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].everyone)
        controls = [item for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.label]
        self.assertEqual([item.label for item in controls], ['Older', 'Newer', 'Support'])
        self.assertTrue(controls[1].disabled)
        denied = SimpleNamespace(user=SimpleNamespace(id=6), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
        await view.toggle(interaction)
        self.assertIn('Updated member counts', str(interaction.response.edit_message.await_args.kwargs['view'].to_components()))
        await controls[0].callback(interaction)
        next_view = interaction.response.edit_message.await_args.kwargs['view']
        self.assertIn(CHANGES[1]['revision'], str(next_view.to_components()))
        self.assertIn('**Committed**', str(next_view.to_components()))
        await next_view.change(interaction, len(CHANGES))
        interaction.response.send_message.assert_awaited_once()

    async def test_select_navigation_and_invalid_values(self):
        view = ChangelogView(5)
        interaction = SimpleNamespace(data={'values': ['2']}, response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
        await view.choose(interaction)
        self.assertIn(CHANGES[2]['revision'], str(interaction.response.edit_message.await_args.kwargs['view'].to_components()))
        interaction.data = {'values': ['invalid']}
        await view.choose(interaction)
        interaction.response.send_message.assert_awaited_once()
