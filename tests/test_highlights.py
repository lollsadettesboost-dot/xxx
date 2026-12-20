import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.highlights import Highlights
from utils import db


class HighlightTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(get_context=AsyncMock(return_value=SimpleNamespace(prefix=None)))
        self.cog = Highlights(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=2), send=AsyncMock())
        self.member = SimpleNamespace(id=2, bot=False, send=AsyncMock())
        self.perms = SimpleNamespace(view_channel=False, read_message_history=False)
        self.guild = SimpleNamespace(id=1, name='Example', get_member=lambda uid: self.member if uid == 2 else None)
        self.channel = SimpleNamespace(permissions_for=lambda member: self.perms, is_nsfw=lambda: False)
        self.message = SimpleNamespace(guild=self.guild, channel=self.channel, author=SimpleNamespace(id=3),
                                       content='hello there', jump_url='https://discord.com/channels/1/2/3')

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_highlights_are_persistent_permission_checked_and_throttled(self):
        await Highlights.highlight_add.callback(self.cog, self.ctx, word='HELLO')
        restored = Highlights(self.bot)
        await restored.cog_load()
        await restored.on_message(self.message)
        self.member.send.assert_not_awaited()
        self.perms.view_channel = self.perms.read_message_history = True
        await restored.on_message(self.message)
        self.member.send.assert_awaited_once()
        await restored.on_message(self.message)
        self.member.send.assert_awaited_once()
        await Highlights.highlight_clear.callback(restored, self.ctx)
        self.assertFalse(restored.words)

    async def test_age_restricted_channel_never_sends_excerpt_and_commands_are_skipped(self):
        await Highlights.highlight_add.callback(self.cog, self.ctx, word='hello')
        self.perms.view_channel = self.perms.read_message_history = True
        self.channel.is_nsfw = lambda: True
        self.bot.get_context.return_value = SimpleNamespace(prefix=',')
        await self.cog.on_message(self.message)
        self.member.send.assert_not_awaited()
        self.bot.get_context.return_value = SimpleNamespace(prefix=None)
        await self.cog.on_message(self.message)
        self.assertNotIn('hello there', self.member.send.await_args.args[0])
