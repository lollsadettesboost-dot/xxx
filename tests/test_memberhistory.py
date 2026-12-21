import os
import tempfile
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
from cogs.memberhistory import MemberHistory
from utils import db


class MemberHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = MemberHistory(None)
        await self.cog.cog_load()
        self.author = SimpleNamespace(id=1, guild_permissions=discord.Permissions.none())
        self.user = SimpleNamespace(id=2)
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=11), author=self.author, send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_nicknames_are_server_scoped_and_clear_respects_scope(self):
        await self.cog.record(2, None, 'username', 'Global', 15)
        await self.cog.record(2, 11, 'nickname', 'Local', 15)
        await self.cog.record(2, 12, 'nickname', 'Private', 15)
        await MemberHistory.namehistory.callback(self.cog, self.ctx, self.user)
        output = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Global', output)
        self.assertIn('Local', output)
        self.assertNotIn('Private', output)
        with self.assertRaises(commands.MissingPermissions):
            await MemberHistory.clearnames.callback(self.cog, self.ctx, self.user)
        self.author.guild_permissions = discord.Permissions(manage_guild=True)
        await MemberHistory.clearnames.callback(self.cog, self.ctx, self.user)
        rows = await db.fetchall('SELECT guild_id,kind FROM identity_history WHERE user_id=2 ORDER BY id')
        self.assertEqual(rows, [(None, 'username'), (12, 'nickname')])

    async def test_history_is_bounded_and_leave_saves_roles(self):
        for i in range(18):
            await self.cog.record(2, None, 'username', str(i), 15)
        self.assertEqual((await db.fetchone('SELECT COUNT(*) FROM identity_history'))[0], 15)
        role = SimpleNamespace(id=77, is_default=lambda: False)
        temporary_role = SimpleNamespace(id=88, is_default=lambda: False)
        everyone = SimpleNamespace(id=11, is_default=lambda: True)
        await db.execute('INSERT INTO temporary_roles VALUES (11, 2, 88, 9999999999, 1)')
        member = SimpleNamespace(guild=SimpleNamespace(id=11), id=2, roles=[everyone, role, temporary_role])
        await self.cog.on_member_remove(member)
        row = await db.fetchone('SELECT role_ids FROM member_role_snapshots WHERE guild_id=11 AND user_id=2')
        self.assertEqual(row[0], '[77]')
        self.assertEqual((await db.fetchone('SELECT COUNT(*) FROM member_leaves'))[0], 1)

    async def test_failed_snapshot_does_not_commit_partial_leave(self):
        await db.execute("CREATE TRIGGER reject_snapshot BEFORE INSERT ON member_role_snapshots BEGIN SELECT RAISE(ABORT, 'failure'); END")
        member = SimpleNamespace(guild=SimpleNamespace(id=11), id=2, roles=[])
        with self.assertRaises(sqlite3.IntegrityError):
            await self.cog.on_member_remove(member)
        await db.execute('INSERT INTO guilds(guild_id,prefix) VALUES (?,?)', 11, '!')
        self.assertEqual(await db.fetchone('SELECT COUNT(*) FROM member_leaves'), (0,))

    async def test_avatar_history_opt_out_survives_cog_reload_and_can_resume(self):
        await self.cog.record(1, None, 'avatar', 'first', 10)
        await MemberHistory.avatarhistory_off.callback(self.cog, self.ctx)
        await self.cog.record(1, None, 'avatar', 'ignored', 10)
        await self.cog.cog_load()
        await self.cog.record(1, None, 'avatar', 'still ignored', 10)
        self.assertEqual(await db.fetchall("SELECT value FROM identity_history WHERE kind='avatar'"), [('first',)])
        await MemberHistory.avatarhistory_on.callback(self.cog, self.ctx)
        await self.cog.record(1, None, 'avatar', 'second', 10)
        self.assertEqual(await db.fetchall("SELECT value FROM identity_history WHERE kind='avatar' ORDER BY id"),
                         [('first',), ('second',)])
