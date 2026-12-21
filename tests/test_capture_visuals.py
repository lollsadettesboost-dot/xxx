import unittest
import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from PIL import Image

from cogs.serverstats import StatsView
from cogs.utility import Utility
from utils import emojis as E


class CaptureVisualTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_uses_captured_layout_and_actual_entries(self):
        calls = []
        async def audit_logs(limit):
            calls.append(limit)
            yield SimpleNamespace(action='AuditLogAction.channel_delete', target=SimpleNamespace(id=55),
                                  user=SimpleNamespace(mention='<@77>'),
                                  created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc))
        guild = SimpleNamespace(id=1, name='Example', icon=None, audit_logs=audit_logs)
        ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(id=1), send=AsyncMock())
        await Utility.audit.callback(Utility(None), ctx)
        payload = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertEqual(calls, [20])
        self.assertIn('-# Audit log for @ Example', payload)
        self.assertIn('### 1 entry', payload)
        self.assertIn('`1` Channel Delete `55`', payload)
        self.assertIn('Page 1/1', payload)
    async def test_stats_tabs_use_white_slots_and_reject_other_users(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=1), guild=SimpleNamespace(name='Example'))
        state = StatsView(None, ctx)
        self.assertEqual(state.period, '1M')
        self.assertEqual(state.caption(), '-# Example · message analytics')
        state.tab = 'activity'
        self.assertEqual(state.caption(), '-# Example · activity over the last 30 days')
        view = state.build('stats.png')
        self.assertNotIsInstance(view, discord.ui.LayoutView)
        self.assertFalse(any(isinstance(item, discord.ui.Select) for item in view.walk_children()))
        buttons = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        self.assertEqual([str(item.emoji) for item in buttons],
                         [str(E.UI_STATS_CARD), str(E.UI_STATS_OVERVIEW), str(E.UI_STATS_GRAPH), str(E.UI_STATS_MEMBERS)])
        interaction = SimpleNamespace(user=SimpleNamespace(id=2), response=SimpleNamespace(send_message=AsyncMock()))
        await buttons[1].callback(interaction)
        interaction.response.send_message.assert_awaited_once()

    def test_new_captured_emoji_are_white_and_registered(self):
        slots = ('ui_page_jump', 'ui_stats_card', 'ui_stats_overview', 'ui_stats_graph', 'ui_stats_members',
                 'ui_info_users', 'ui_info_servers', 'ui_info_created', 'ui_info_latency', 'ui_info_launched',
                 'ui_online', 'ui_members', 'ui_bots', 'ui_separator', 'ui_info_clusters',
                 'ui_info_restarted', 'ui_info_support', 'ui_info_website')
        for slot in slots:
            self.assertIn(slot, E.UI_SLOTS)
            with Image.open(Path(__file__).resolve().parents[1] / 'emoji_images' / f'{slot}.png') as image:
                pixels = image.convert('RGBA').getdata()
                self.assertTrue(all(red == green == blue == 255 for red, green, blue, alpha in pixels if alpha))
