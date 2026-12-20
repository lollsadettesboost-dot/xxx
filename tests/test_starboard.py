import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from cogs.starboard import Starboard
from utils import db, emojis as E


class StarboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.source = SimpleNamespace(id=11, name='general', overwrites={},
                                      permissions_for=Mock(return_value=SimpleNamespace(view_channel=True)))
        self.source.fetch_message = AsyncMock(return_value=SimpleNamespace(
            reactions=[SimpleNamespace(emoji=discord.PartialEmoji.from_str(E.STAR), count=3)],
            content='Hello', author=SimpleNamespace(display_name='User'),
            jump_url='https://discord.com/channels/1/11/42', attachments=[]))
        self.target = SimpleNamespace(id=12, mention='<#12>', send=AsyncMock(),
                                      permissions_for=Mock(return_value=SimpleNamespace(view_channel=True, send_messages=True)))
        self.guild = SimpleNamespace(id=1, me=object(), default_role=object(),
                                     get_channel_or_thread=Mock(return_value=self.source),
                                     get_channel=Mock(return_value=self.target))
        self.cog = Starboard(SimpleNamespace(user=SimpleNamespace(id=999), get_guild=Mock(return_value=self.guild)))
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        self.payload = SimpleNamespace(guild_id=1, channel_id=11, message_id=42, user_id=3,
                                       emoji=discord.PartialEmoji.from_str(E.STAR), member=SimpleNamespace(bot=False))

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_threshold_and_concurrent_reactions_post_once(self):
        await Starboard.starboard.callback(self.cog, self.ctx, self.target, 3)
        await asyncio.gather(*(self.cog.on_raw_reaction_add(self.payload) for _ in range(4)))
        self.target.send.assert_awaited_once()
        self.assertEqual(await db.fetchone('SELECT message_id FROM starboard_posts WHERE guild_id=?', 1), (42,))
        await Starboard(self.cog.bot).on_raw_reaction_add(self.payload)
        self.target.send.assert_awaited_once()

    async def test_private_channel_and_low_count_are_not_posted(self):
        await Starboard.starboard.callback(self.cog, self.ctx, self.target, 4)
        await self.cog.on_raw_reaction_add(self.payload)
        self.target.send.assert_not_awaited()
        self.source.overwrites = {'restricted': SimpleNamespace(view_channel=False)}
        await Starboard.starboard.callback(self.cog, self.ctx, self.target, 1)
        await self.cog.on_raw_reaction_add(self.payload)
        self.target.send.assert_not_awaited()
        await Starboard.starboard_off.callback(self.cog, self.ctx)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM starboard_config WHERE guild_id=?', 1))
