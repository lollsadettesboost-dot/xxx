import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from PIL import Image

from cogs.serverstats import StatsView
from utils import emojis as E


class CaptureVisualTests(unittest.IsolatedAsyncioTestCase):
    async def test_stats_tabs_use_white_slots_and_reject_other_users(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=1))
        view = StatsView(None, ctx).build('stats.png')
        buttons = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        self.assertEqual([str(item.emoji) for item in buttons],
                         [str(E.UI_STATS_CARD), str(E.UI_STATS_OVERVIEW), str(E.UI_STATS_GRAPH), str(E.UI_STATS_MEMBERS)])
        interaction = SimpleNamespace(user=SimpleNamespace(id=2), response=SimpleNamespace(send_message=AsyncMock()))
        await buttons[1].callback(interaction)
        interaction.response.send_message.assert_awaited_once()

    def test_new_captured_emoji_are_white_and_registered(self):
        slots = ('ui_page_jump', 'ui_stats_card', 'ui_stats_overview', 'ui_stats_graph', 'ui_stats_members',
                 'ui_info_users', 'ui_info_servers', 'ui_info_created', 'ui_info_latency', 'ui_info_launched',
                 'ui_online', 'ui_members', 'ui_bots', 'ui_separator')
        for slot in slots:
            self.assertIn(slot, E.UI_SLOTS)
            with Image.open(Path(__file__).resolve().parents[1] / 'emoji_images' / f'{slot}.png') as image:
                pixels = image.convert('RGBA').getdata()
                self.assertTrue(all(red == green == blue == 255 for red, green, blue, alpha in pixels if alpha))
