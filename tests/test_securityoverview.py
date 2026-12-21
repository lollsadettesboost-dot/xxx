import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from cogs.securityoverview import SecurityOverview, SecurityView
from utils.ui import ACCENT


class SecurityOverviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_security_card_shows_live_settings_and_guards_controls(self):
        raid = SimpleNamespace(config=AsyncMock(return_value=(1, 'ban', 4, 10, 0)))
        risk = SimpleNamespace(config=AsyncMock(return_value=('strip', {'manage_roles'})))
        cog = SecurityOverview(SimpleNamespace(get_cog={'AntiRaid': raid, 'RiskSecurity': risk}.get))
        author = SimpleNamespace(id=42, guild_permissions=SimpleNamespace(administrator=True))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), author=author, prefix=',', send=AsyncMock())
        with patch('cogs.securityoverview.antinuke_row', AsyncMock(return_value=(1, 'kick'))), \
             patch('cogs.securityoverview.get_cfg', AsyncMock(return_value={'enabled': True})):
            await SecurityOverview.security_setup.callback(cog, ctx)
            view = ctx.send.await_args.kwargs['view']
            self.assertIsInstance(view, SecurityView)
            self.assertEqual(view.to_components()[0]['accent_color'], ACCENT)
            self.assertIn('4 joins / 10s', str(view.to_components()))
            denied = SimpleNamespace(user=SimpleNamespace(id=99), guild_id=1,
                                     response=SimpleNamespace(send_message=AsyncMock()))
            self.assertFalse(await view.interaction_check(denied))
            interaction = SimpleNamespace(user=author, guild_id=1,
                                          response=SimpleNamespace(edit_message=AsyncMock()))
            self.assertTrue(await view.interaction_check(interaction))
            await view.refresh(interaction)
            self.assertIn('AutoMod', str(interaction.response.edit_message.await_args.kwargs['view'].to_components()))

    async def test_security_opens_help_and_setup_preserves_the_overview(self):
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none(), help_command=None)
        bot._connection.user = SimpleNamespace(display_avatar=SimpleNamespace(url='https://example.com/icon.png'))
        cog = SecurityOverview(bot)
        await bot.add_cog(cog)
        ctx = SimpleNamespace(bot=bot, command=bot.get_command('security'), prefix=',',
                              author=SimpleNamespace(id=42), guild=SimpleNamespace(id=1), send=AsyncMock())
        try:
            await SecurityOverview.security.callback(cog, ctx)
            content = str(ctx.send.await_args.kwargs['view'].to_components())
            self.assertIn('Check how well this server is protected', content)
            self.assertIn('security (setup)', content)
            self.assertIsNotNone(bot.get_command('security setup'))
            self.assertTrue(SecurityOverview.security.checks)
        finally:
            await bot.close()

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
