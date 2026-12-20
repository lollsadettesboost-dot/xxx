import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.temporaryresources import TemporaryResources
from cogs.memberhistory import MemberHistory
from utils import db


class Role:
    def __init__(self, position):
        self.position = position
        self.id = 3
        self.managed = False
    def is_default(self):
        return False
    def __lt__(self, other):
        return self.position < other.position


class TemporaryResourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.role = Role(2)
        self.member = SimpleNamespace(id=2, top_role=Role(1), roles=[], add_roles=AsyncMock(), remove_roles=AsyncMock())
        self.guild = SimpleNamespace(id=1, owner_id=9, me=SimpleNamespace(id=10, top_role=Role(8)),
                                     get_member=lambda uid: self.member, get_role=lambda rid: self.role, get_channel=lambda cid: None)
        self.bot = SimpleNamespace(get_guild=lambda gid: self.guild, wait_until_ready=AsyncMock())
        self.cog = TemporaryResources(self.bot)
        await self.cog.cog_load()
        self.cog.expire.cancel()
        self.ctx = SimpleNamespace(guild=self.guild, author=SimpleNamespace(id=4, top_role=Role(6)),
                                   channel=SimpleNamespace(id=7), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_existing_role_is_never_scheduled_for_removal(self):
        self.member.roles = [self.role]
        await TemporaryResources.temprole.callback(self.cog, self.ctx, self.member, self.role, '1h')
        self.member.add_roles.assert_not_awaited()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM temporary_roles'))

    async def test_expiry_fetches_uncached_member_and_clears_record(self):
        self.member.roles = [self.role]
        self.guild.get_member = lambda uid: None
        self.guild.fetch_member = AsyncMock(return_value=self.member)
        await db.execute('INSERT INTO temporary_roles VALUES (1,2,3,0,7)')
        await self.cog.expire_due()
        self.guild.fetch_member.assert_awaited_once_with(2)
        self.member.remove_roles.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM temporary_roles'))
        history = MemberHistory(None)
        await history.cog_load()
        self.member.guild = self.guild
        await history.on_member_remove(self.member)
        self.assertEqual((await db.fetchone('SELECT role_ids FROM member_role_snapshots WHERE guild_id=1 AND user_id=2'))[0], '[]')
