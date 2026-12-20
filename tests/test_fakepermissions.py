import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.fakepermissions import FakePermissions
from utils import db


class FakePermissionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = FakePermissions()
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_labels_do_not_change_discord_permissions(self):
        role = SimpleNamespace(id=2, permissions=discord.Permissions.none(), edit=AsyncMock())
        await FakePermissions.add.callback(self.cog, self.ctx, role, label='Administrator')
        self.assertFalse(role.permissions.administrator)
        role.edit.assert_not_awaited()
        await FakePermissions.list_labels.callback(self.cog, self.ctx, role)
        self.assertIn('do not grant', str(self.ctx.send.await_args.kwargs['view'].to_components()))
