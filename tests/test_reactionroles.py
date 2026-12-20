import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from cogs.reactionroles import ReactionRoles, emoji_key
from utils import db


class Role:
    def __init__(self, role_id, position, managed=False):
        self.id, self.position, self.managed = role_id, position, managed
        self.name = 'Member'

    def __ge__(self, other):
        return self.position >= other.position

    def is_default(self):
        return False


class ReactionRoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.role = Role(55, 1)
        self.member = SimpleNamespace(bot=False, add_roles=AsyncMock(), remove_roles=AsyncMock())
        self.me = SimpleNamespace(top_role=Role(5, 10), guild_permissions=SimpleNamespace(manage_roles=True))
        self.guild = SimpleNamespace(id=123, owner_id=1, me=self.me, get_role=Mock(return_value=self.role),
                                     get_member=Mock(return_value=self.member), fetch_member=AsyncMock())
        self.bot = SimpleNamespace(user=SimpleNamespace(id=999), get_guild=Mock(return_value=self.guild))
        self.cog = ReactionRoles(self.bot)
        await self.cog.cog_load()
        self.message = SimpleNamespace(id=42, add_reaction=AsyncMock())
        self.ctx = SimpleNamespace(guild=self.guild, author=SimpleNamespace(id=1, top_role=Role(1, 20)),
                                   channel=SimpleNamespace(fetch_message=AsyncMock(return_value=self.message)), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_configuration_and_add_remove_use_stable_custom_id(self):
        await ReactionRoles.reactionrole.callback(self.cog, self.ctx, 42, '<:star:123456789012345678>', self.role)
        row = await db.fetchone('SELECT role_id FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji=?', 123, 42, '123456789012345678')
        self.assertEqual(row, (55,))
        payload = SimpleNamespace(guild_id=123, message_id=42, user_id=77,
                                  emoji=discord.PartialEmoji(name='renamed', id=123456789012345678), member=self.member)
        await self.cog.on_raw_reaction_add(payload)
        await self.cog.on_raw_reaction_remove(payload)
        self.member.add_roles.assert_awaited_once_with(self.role, reason='Reaction role')
        self.member.remove_roles.assert_awaited_once_with(self.role, reason='Reaction role')
        self.assertEqual(emoji_key(discord.PartialEmoji(name='⭐')), '⭐')

    async def test_hierarchy_and_guild_isolation(self):
        self.role.position = 10
        await ReactionRoles.reactionrole.callback(self.cog, self.ctx, 42, '⭐', self.role)
        self.ctx.channel.fetch_message.assert_not_awaited()
        self.role.position = 1
        await ReactionRoles.reactionrole.callback(self.cog, self.ctx, 42, '⭐', self.role)
        payload = SimpleNamespace(guild_id=124, message_id=42, user_id=77, emoji=discord.PartialEmoji(name='⭐'), member=self.member)
        await self.cog.on_raw_reaction_add(payload)
        self.member.add_roles.assert_not_awaited()
        self.assertTrue(ReactionRoles.reactionrole.checks)
