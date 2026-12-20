import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.categoryorganizer import CategoryOrganizer, OrganizePanel, batches_for


def channel(name, ident, category_id=None, position=0, kind=discord.ChannelType.text):
    return SimpleNamespace(name=name, id=ident, category_id=category_id, position=position,
                           type=kind, edit=AsyncMock())


class BatchTests(unittest.TestCase):
    def test_alphabetic_distribution_ignores_selected_categories(self):
        channels = [channel('room10', 1), channel('room2', 2), channel('room1', 3),
                    channel('excluded', 4, category_id=8),
                    channel('category', 8, kind=discord.ChannelType.category)]
        batches = batches_for(channels, ['A', 'B'], {8}, True)
        self.assertEqual([[ch.name for ch in group] for group in batches], [['room1', 'room2'], ['room10']])

    def test_position_distribution_is_even(self):
        channels = [channel(str(i), i, position=i) for i in [4, 2, 0, 3, 1]]
        batches = batches_for(channels, ['A', 'B'], set(), False)
        self.assertEqual([[ch.position for ch in group] for group in batches], [[0, 1, 2], [3, 4]])


class OrganizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_existing_category_uses_overflow_and_preserves_permissions(self):
        existing = channel('A', 100, kind=discord.ChannelType.category)
        occupied = [channel(f'old{i}', i, category_id=100, position=100 + i) for i in range(50)]
        new = channel('first', 999, position=0)
        overflow = channel('A 2', 101, kind=discord.ChannelType.category)
        other = channel('B', 102, kind=discord.ChannelType.category)
        guild = SimpleNamespace(channels=[existing, *occupied, new], create_category=AsyncMock(side_effect=[overflow, other]))
        moved, failed = await CategoryOrganizer(None).organize(guild, ['A', 'B'], set(), False)
        self.assertEqual((moved, failed), (51, 0))
        self.assertEqual(guild.create_category.await_args_list[0].args, ('A 2',))
        self.assertIs(new.edit.await_args.kwargs['category'], overflow)
        self.assertFalse(new.edit.await_args.kwargs['sync_permissions'])

    async def test_panel_blocks_another_user(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=1), guild=SimpleNamespace(id=2))
        panel = OrganizePanel(CategoryOrganizer(None), ctx, False)
        interaction = SimpleNamespace(user=SimpleNamespace(id=3), guild=SimpleNamespace(id=2),
                                      response=SimpleNamespace(send_message=AsyncMock()))
        await panel.run(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])

    async def test_second_run_is_blocked(self):
        cog = CategoryOrganizer(None)
        cog.running.add(2)
        ctx = SimpleNamespace(author=SimpleNamespace(id=1), guild=SimpleNamespace(id=2))
        panel = OrganizePanel(cog, ctx, False)
        interaction = SimpleNamespace(user=SimpleNamespace(id=1, guild_permissions=SimpleNamespace(administrator=True)),
                                      guild=SimpleNamespace(id=2), response=SimpleNamespace(send_message=AsyncMock()))
        await panel.run(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertIn('already running', interaction.response.send_message.await_args.args[0])


if __name__ == '__main__':
    unittest.main()
