import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.pingonjoin import PingOnJoin, PingOnJoinPanel
from utils import db


class PingOnJoinTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = PingOnJoin(SimpleNamespace())
        await self.cog.cog_load()
        self.message = SimpleNamespace(delete=AsyncMock())
        self.channel = SimpleNamespace(id=2, send=AsyncMock(return_value=self.message),
                                       permissions_for=lambda _: SimpleNamespace(view_channel=True, send_messages=True))
        self.guild = SimpleNamespace(id=1, name='Server', icon=None, me=object(), get_channel=lambda ident: self.channel if ident == 2 else None)
        self.member = SimpleNamespace(id=3, mention='<@3>', guild=self.guild)
        self.author = SimpleNamespace(id=4, guild_permissions=discord.Permissions(manage_guild=True))
        self.ctx = SimpleNamespace(guild=self.guild, author=self.author, send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_opt_in_pings_are_deleted_and_limited_to_joining_member(self):
        await self.cog.on_member_join(self.member)
        self.channel.send.assert_not_awaited()
        await self.cog.change_channel(1, 2, True)
        await self.cog.set_enabled(1, True)
        await self.cog.on_member_join(self.member)
        self.channel.send.assert_awaited_once()
        mentions = self.channel.send.await_args.kwargs['allowed_mentions']
        self.assertEqual(mentions.users, [self.member])
        self.assertFalse(mentions.everyone)
        self.message.delete.assert_awaited_once()
        await self.cog.change_channel(1, 2, False)
        self.assertEqual(await self.cog.settings(1), (False, []))

    async def test_panel_enables_only_for_its_author(self):
        await self.cog.change_channel(1, 2, True)
        view = await PingOnJoinPanel(self.ctx, self.cog).view()
        enable = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Enable')
        response = SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock())
        interaction = SimpleNamespace(user=self.author, guild_id=1, response=response)
        await enable.callback(interaction)
        self.assertTrue((await self.cog.settings(1))[0])
        interaction.user = SimpleNamespace(id=9, guild_permissions=discord.Permissions(administrator=True))
        await enable.callback(interaction)
        response.send_message.assert_awaited_once()
