import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cogs.channelrules import ChannelRules
from utils import db


class ChannelRuleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.channel = SimpleNamespace(id=2, mention='<#2>', permissions_for=Mock(return_value=SimpleNamespace(manage_messages=True)))
        self.guild = SimpleNamespace(id=1, me=object(), get_channel_or_thread=Mock(return_value=self.channel))
        self.bot = SimpleNamespace(get_context=AsyncMock(return_value=SimpleNamespace(prefix=None)), get_guild=Mock(return_value=self.guild))
        self.cog = ChannelRules(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=self.guild, channel=self.channel, send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_image_only_preserves_commands_images_and_moderators(self):
        await ChannelRules.imageonly.callback(self.cog, self.ctx, self.channel)
        author = SimpleNamespace(bot=False, guild_permissions=SimpleNamespace(manage_messages=False))
        message = SimpleNamespace(guild=self.guild, channel=self.channel, author=author, attachments=[], content='hello', delete=AsyncMock())
        await self.cog.on_message(message)
        message.delete.assert_awaited_once()
        message.delete.reset_mock()
        self.bot.get_context.return_value = SimpleNamespace(prefix=',')
        await self.cog.on_message(message)
        message.delete.assert_not_awaited()
        self.bot.get_context.return_value = SimpleNamespace(prefix=None)
        message.content = 'https://example.com/a.png'
        await self.cog.on_message(message)
        message.delete.assert_not_awaited()
        author.guild_permissions.manage_messages = True
        message.content = 'hello'
        await self.cog.on_message(message)
        message.delete.assert_not_awaited()

    async def test_antiselfreact_ignores_bots_and_other_messages(self):
        await ChannelRules.antiselfreact.callback(self.cog, self.ctx, 'on')
        member = SimpleNamespace(id=3, bot=False)
        message = SimpleNamespace(author=SimpleNamespace(id=3), remove_reaction=AsyncMock())
        self.channel.fetch_message = AsyncMock(return_value=message)
        payload = SimpleNamespace(guild_id=1, channel_id=2, message_id=4, user_id=3, member=member, emoji='⭐')
        await self.cog.on_raw_reaction_add(payload)
        message.remove_reaction.assert_awaited_once_with('⭐', member)
        member.bot = True
        await self.cog.on_raw_reaction_add(payload)
        message.remove_reaction.assert_awaited_once()
        restored = ChannelRules(self.bot)
        await restored.cog_load()
        self.assertIn(1, restored.anti_self_react)
        self.assertTrue(ChannelRules.antiselfreact.checks)

    async def test_required_media_persists_and_preserves_commands(self):
        await ChannelRules.reqattach.callback(self.cog, self.ctx, self.channel)
        restored = ChannelRules(self.bot)
        await restored.cog_load()
        author = SimpleNamespace(bot=False, guild_permissions=SimpleNamespace(manage_messages=False))
        message = SimpleNamespace(guild=self.guild, channel=self.channel, author=author, attachments=[], content='hello', delete=AsyncMock())
        await restored.on_message(message)
        message.delete.assert_awaited_once()
        message.delete.reset_mock()
        message.attachments = [SimpleNamespace(content_type='video/mp4')]
        await restored.on_message(message)
        message.delete.assert_not_awaited()
        message.attachments = []
        self.bot.get_context.return_value = SimpleNamespace(prefix=',')
        await restored.on_message(message)
        message.delete.assert_not_awaited()
        await ChannelRules.unreqattach.callback(restored, self.ctx, self.channel)
        self.assertNotIn((1, 2), restored.required_media)
        self.assertTrue(ChannelRules.reqattach.checks and ChannelRules.unreqattach.checks)

    async def test_screening_runs_only_for_monitored_non_command_messages(self):
        age = SimpleNamespace(channels={(1, 2)}, scan=AsyncMock())
        self.bot.get_cog = Mock(return_value=age)
        author = SimpleNamespace(bot=False, guild_permissions=SimpleNamespace(manage_messages=False))
        message = SimpleNamespace(guild=self.guild, channel=self.channel, author=author, attachments=[], content='hello', delete=AsyncMock())
        await self.cog.on_message(message)
        age.scan.assert_awaited_once_with(message)
        self.bot.get_context.return_value = SimpleNamespace(prefix=',')
        await self.cog.on_message(message)
        age.scan.assert_awaited_once()
