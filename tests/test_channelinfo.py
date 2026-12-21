import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.utility import ChannelInfoView, Utility


class ChannelInfoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = SimpleNamespace(id=42, voice=None)
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=123), author=self.author, send=AsyncMock())
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id, self.channel.name = 99, 'support'
        self.channel.type, self.channel.position = discord.ChannelType.text, 3
        self.channel.created_at = datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)
        self.channel.category = SimpleNamespace(name='Help')
        self.channel.slowmode_delay, self.channel.topic = 10, 'Welcome to support'
        self.channel.is_nsfw.return_value = False
        self.channel.permissions_for.return_value = discord.Permissions(view_channel=True, send_messages=True)
        self.ctx.channel = self.channel

    async def test_text_channel_has_owned_expandable_settings_and_real_permissions(self):
        await Utility.channelinfo.callback(Utility(SimpleNamespace()), self.ctx, self.channel)
        sent = self.ctx.send.await_args.kwargs
        view = sent['view']
        self.assertIsInstance(view, ChannelInfoView)
        self.assertIn('support', str(view.to_components()))
        self.assertIn('Slowmode 10s', str(view.to_components()))
        self.assertFalse(sent['allowed_mentions'].everyone)
        denied = SimpleNamespace(user=SimpleNamespace(id=7), guild_id=123,
                                 response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        interaction = SimpleNamespace(user=self.author, guild_id=123,
                                      response=SimpleNamespace(edit_message=AsyncMock()))
        self.assertTrue(await view.interaction_check(interaction))
        controls = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        await controls[1].callback(interaction)
        self.assertIn('Welcome to support', str(interaction.response.edit_message.await_args.kwargs['view'].to_components()))
        await controls[2].callback(interaction)
        text = str(interaction.response.edit_message.await_args.kwargs['view'].to_components())
        self.assertIn('**View channel** Yes', text)
        self.assertIn('**Connect to voice** No', text)

    async def test_voice_channel_keeps_existing_details_and_mention_safety(self):
        channel = MagicMock(spec=discord.VoiceChannel)
        channel.id, channel.name, channel.type, channel.position = 100, 'Lounge', discord.ChannelType.voice, 1
        channel.created_at = datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc)
        channel.category = None
        channel.user_limit, channel.bitrate, channel.rtc_region = 5, 64000, None
        channel.members = [SimpleNamespace(mention='<@10>'), SimpleNamespace(mention='<@11>')]
        channel.permissions_for.return_value = discord.Permissions(view_channel=True, connect=True)
        self.author.voice = SimpleNamespace(channel=channel)
        await Utility.vcinfo.callback(Utility(SimpleNamespace()), self.ctx)
        sent = self.ctx.send.await_args.kwargs
        view = sent['view']
        self.assertIn('2/5 connected', str(view.to_components()))
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        controls = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        await controls[1].callback(interaction)
        text = str(interaction.response.edit_message.await_args.kwargs['view'].to_components())
        self.assertIn('`64` kbps', text)
        self.assertIn('<@10>', text)
        self.assertFalse(sent['allowed_mentions'].users)

    async def test_voice_command_without_channel_shows_usage(self):
        self.ctx.command = Utility.vcinfo
        self.ctx.prefix = ','
        self.ctx.clean_prefix = ','
        await Utility.vcinfo.callback(Utility(SimpleNamespace()), self.ctx)
        self.ctx.send.assert_awaited_once()
