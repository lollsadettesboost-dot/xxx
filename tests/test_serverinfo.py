import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.utility import ServerInfoView, Utility


class ServerInfoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = SimpleNamespace(id=42)
        self.guild = SimpleNamespace(
            id=123, name='Example', owner_id=9, description='A server',
            created_at=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc),
            icon=SimpleNamespace(url='https://example.com/icon.png'),
            banner=SimpleNamespace(url='https://example.com/banner.png'),
            member_count=100, approximate_presence_count=None, chunked=False,
            members=[SimpleNamespace(bot=True, status=discord.Status.online),
                     SimpleNamespace(bot=False, status=discord.Status.offline)],
            channels=[1, 2, 3, 4], text_channels=[1, 2], voice_channels=[3], categories=[4],
            roles=[1, 2], emojis=[1], stickers=[], premium_tier=0, premium_subscription_count=0,
            emoji_limit=50, sticker_limit=5, filesize_limit=25 * 1024 * 1024,
            verification_level=discord.VerificationLevel.low, explicit_content_filter=discord.ContentFilter.all_members,
            mfa_level=discord.MFALevel.disabled, default_notifications=discord.NotificationLevel.only_mentions,
            features=['COMMUNITY', 'NEWS'], preferred_locale='en-US')
        self.bot = SimpleNamespace(intents=SimpleNamespace(presences=False))
        self.ctx = SimpleNamespace(guild=self.guild, author=self.author, send=AsyncMock())

    async def test_command_displays_summary_and_preserves_existing_details(self):
        await Utility.serverinfo.callback(Utility(self.bot), self.ctx)
        sent = self.ctx.send.await_args.kwargs
        view = sent['view']
        self.assertIsInstance(view, ServerInfoView)
        rendered = str(view.to_components())
        for expected in ('Example', '<@9>', '`123`', '100', 'cached bots', '2 text, 1 voice, 1 categories',
                         'Level 0 with 0 boosts', 'Low verification', '2 turned on', 'banner.png'):
            self.assertIn(expected, rendered)
        self.assertNotIn('online', rendered)
        self.assertFalse(sent['allowed_mentions'].everyone)

    async def test_sections_toggle_and_only_owner_can_use_controls(self):
        view = ServerInfoView(self.ctx, self.bot)
        denied = SimpleNamespace(user=SimpleNamespace(id=7), guild_id=123,
                                 response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        denied.response.send_message.assert_awaited_once()
        wrong_guild = SimpleNamespace(user=self.author, guild_id=999,
                                      response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(wrong_guild))
        interaction = SimpleNamespace(user=self.author, guild_id=123,
                                      response=SimpleNamespace(edit_message=AsyncMock()))
        self.assertTrue(await view.interaction_check(interaction))
        controls = [item for item in view.walk_children() if isinstance(item, discord.ui.Button) and not item.label]
        for control, expected in zip(controls, ('**All channels** `4`', '**Emoji slots** `50`',
                                                '**Content filter** All Members', '• Community')):
            await control.callback(interaction)
            updated = interaction.response.edit_message.await_args.kwargs['view']
            self.assertIn(expected, str(updated.to_components()))
            if expected == '**Content filter** All Members':
                self.assertIn('**MFA level** Disabled', str(updated.to_components()))
                self.assertIn('**Notifications** Only Mentions', str(updated.to_components()))

    async def test_presence_is_shown_only_when_known(self):
        self.guild.approximate_presence_count = 17
        self.assertIn('17 online', str(ServerInfoView(self.ctx, self.bot).to_components()))
        self.guild.approximate_presence_count = None
        self.guild.chunked = True
        self.bot.intents.presences = True
        self.assertIn('1 online', str(ServerInfoView(self.ctx, self.bot).to_components()))

    async def test_more_displays_real_assets_and_long_features_fit(self):
        self.guild.description = 'x' * 1000
        self.guild.features = [f'FEATURE_{index}_' + 'x' * 100 for index in range(80)]
        view = ServerInfoView(self.ctx, self.bot, {'Channels', 'Boosts', 'Security', 'Features'})
        self.assertLessEqual(view.content_length(), 4000)
        self.assertIn('more features', str(view.to_components()))
        interaction = SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        await view.more(interaction)
        sent = interaction.response.send_message.await_args.kwargs
        self.assertTrue(sent['ephemeral'])
        self.assertIn('https://example.com/icon.png', str(sent['view'].to_components()))
        self.assertIn('https://example.com/banner.png', str(sent['view'].to_components()))
