import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.securityoverview import SecurityOverview


class SecurityOverviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_read_existing_state_without_changing_it(self):
        raid = SimpleNamespace(config=AsyncMock(return_value=(1, 'ban', 4, 10, 0)))
        filtering = SimpleNamespace(configs={1: {'enabled': True, 'words': ['example']}})
        voice = SimpleNamespace(cfg=AsyncMock(return_value=(1, 2, None, 'name', 0, 1)))
        cogs = {'AntiRaid': raid, 'SourceFilter': filtering, 'VoiceMaster': voice}
        cog = SecurityOverview(SimpleNamespace(get_cog=cogs.get))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, verification_level='high', explicit_content_filter='all'), send=AsyncMock())
        with patch('cogs.securityoverview.antinuke_row', AsyncMock(return_value=(1, 'kick'))), \
             patch('cogs.securityoverview.get_cfg', AsyncMock(return_value={'enabled': True})):
            await SecurityOverview.sets.callback(cog, ctx)
        result = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Join to Create', result)
        self.assertIn('Configured', result)
        self.assertEqual(filtering.configs, {1: {'enabled': True, 'words': ['example']}})
