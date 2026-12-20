import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
from cogs.misc import Misc
from utils import db


class TodoCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        await db.conn.execute('CREATE TABLE todos (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT, created INTEGER)')
        await db.conn.execute("INSERT INTO todos (user_id, text, created) VALUES (1, 'Old task', 1)")
        await db.conn.commit()
        self.bot = commands.Bot(command_prefix=',', intents=discord.Intents.default())
        await self.bot._async_setup_hook()
        self.cog = Misc(self.bot)
        await self.bot.add_cog(self.cog)
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=1, display_name='User'), send=AsyncMock())

    async def asyncTearDown(self):
        await self.bot.remove_cog('Misc')
        await asyncio.sleep(0)
        await self.bot.close()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_old_tasks_preserved_and_complete_does_not_remove(self):
        self.assertEqual(await db.fetchone('SELECT text, completed FROM todos WHERE user_id=?', 1), ('Old task', 0))
        await Misc.todo_complete.callback(self.cog, self.ctx, 1)
        self.assertEqual(await db.fetchone('SELECT text, completed FROM todos WHERE user_id=?', 1), ('Old task', 1))
        self.assertIs(self.bot.get_command('todo done'), self.bot.get_command('todo remove'))
        await Misc.todo_remove.callback(self.cog, self.ctx, 1)
        self.assertIsNone(await db.fetchone('SELECT id FROM todos WHERE user_id=?', 1))
