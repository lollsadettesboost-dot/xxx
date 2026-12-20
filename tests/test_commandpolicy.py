import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord.ext import commands
from cogs.commandpolicy import CommandPolicy
from utils import db
from utils.checks import CommandDisabledHere, IgnoredCommandUser


class CommandPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_directory = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = commands.Bot(command_prefix=',', intents=__import__('discord').Intents.none(), help_command=None)
        @self.bot.group(name='sample', aliases=['s'])
        async def sample(ctx):
            pass
        @sample.command(name='child', aliases=['c'])
        async def child(ctx):
            pass
        self.policy = CommandPolicy(self.bot)
        await self.bot.add_cog(self.policy)
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock(), command=None,
                                   author=SimpleNamespace(id=10, guild_permissions=__import__('discord').Permissions(administrator=True)))

    async def asyncTearDown(self):
        await self.bot.close()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old_directory)
        self.directory.cleanup()

    async def test_aliases_subcommands_and_guild_isolation(self):
        await CommandPolicy.disable.callback(self.policy, self.ctx, name='s')
        self.assertEqual(self.policy.disabled_commands[1], {'sample'})
        self.ctx.command = self.bot.get_command('s c')
        with self.assertRaises(CommandDisabledHere):
            await self.policy.check_command(self.ctx)
        self.ctx.guild.id = 2
        self.assertTrue(await self.policy.check_command(self.ctx))
        self.ctx.guild.id = 1
        await CommandPolicy.enable.callback(self.policy, self.ctx, name='sample')
        self.assertTrue(await self.policy.check_command(self.ctx))

    async def test_persistence_and_protected_recovery(self):
        await CommandPolicy.disable.callback(self.policy, self.ctx, name='sample child')
        restored = CommandPolicy(self.bot)
        await restored.cog_load()
        self.assertEqual(restored.disabled_commands[1], {'sample child'})
        self.assertIsNone(restored.resolve('enable'))
        self.ctx.command = self.bot.get_command('enable')
        restored.disabled_commands[1].add('enable')
        self.assertTrue(await restored.check_command(self.ctx))
        await restored.cog_unload()

    async def test_ignored_users_persist_and_administrators_can_recover(self):
        await CommandPolicy.ignore.callback(self.policy, self.ctx, self.ctx.author)
        self.ctx.command = self.bot.get_command('sample')
        with self.assertRaises(IgnoredCommandUser):
            await self.policy.check_command(self.ctx)
        self.ctx.command = self.bot.get_command('unignore')
        self.assertTrue(await self.policy.check_command(self.ctx))
        restored = CommandPolicy(self.bot)
        await restored.cog_load()
        self.assertIn(10, restored.ignored_users[1])
        await restored.cog_unload()
        await CommandPolicy.unignore.callback(self.policy, self.ctx, self.ctx.author)
        self.assertNotIn(10, self.policy.ignored_users[1])
