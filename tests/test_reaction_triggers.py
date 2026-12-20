import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.automation import Automation
from utils import db


class ReactionTriggerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Automation(SimpleNamespace())
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), message=SimpleNamespace(add_reaction=AsyncMock()), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_persistence_removal_and_no_duplicate_reaction(self):
        await Automation.trigger_add.callback(self.cog, self.ctx, 'hello', '⭐')
        restored = Automation(SimpleNamespace())
        await restored.cog_load()
        restored.reacts[1] = {'hello': '⭐'}
        message = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=4, send=AsyncMock()),
                                  author=SimpleNamespace(bot=False), content='hello there', add_reaction=AsyncMock())
        await restored.on_message(message)
        message.add_reaction.assert_awaited_once_with('⭐')
        await Automation.trigger_remove.callback(restored, self.ctx, 'HELLO')
        self.assertEqual(await db.fetchall('SELECT * FROM reaction_triggers'), [])
        self.assertTrue(Automation.trigger_add.checks and Automation.trigger_remove.checks)
