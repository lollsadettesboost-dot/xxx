import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
from cogs.commandpolicy import CommandPolicy
from cogs.customcommands import CustomCommands
from utils import db


class CustomCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_directory = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = commands.Bot(command_prefix=',', intents=discord.Intents.none(), help_command=None, case_insensitive=True)
        @self.bot.command(name='existing')
        async def existing(ctx):
            pass
        self.cog = CustomCommands(self.bot)
        await self.bot.add_cog(self.cog)
        self.policy = CommandPolicy(self.bot)
        await self.bot.add_cog(self.policy)
        self.author = SimpleNamespace(id=9, mention='<@9>', guild_permissions=discord.Permissions(manage_guild=True))
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name='Test', member_count=42), author=self.author,
                                   send=AsyncMock(), invoked_with='hello', command=None)

    async def asyncTearDown(self):
        await self.bot.close()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old_directory)
        self.directory.cleanup()

    async def test_responses_persist_and_alias_respects_disable(self):
        await CustomCommands.cc_add.callback(self.cog, self.ctx, 'hello', response='Hello {user}, {server}: {count}')
        await CustomCommands.alias_add.callback(self.cog, self.ctx, 'greet', 'hello')
        restored = CustomCommands(self.bot)
        await restored.cog_load()
        self.assertEqual(restored.resolve(1, 'greet'), 'hello')
        self.ctx.invoked_with = 'greet'
        self.ctx.send.reset_mock()
        self.assertTrue(await self.cog.process(self.ctx))
        self.ctx.send.assert_awaited_once()
        self.assertIn('Hello <@9>, Test: 42', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await CommandPolicy.disable.callback(self.policy, self.ctx, name='greet')
        self.ctx.send.reset_mock()
        await self.cog.process(self.ctx)
        self.assertIn('disabled', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_builtin_alias_dispatches_through_invoke_once(self):
        await CustomCommands.alias_add.callback(self.cog, self.ctx, 'example', 'existing')
        self.ctx.invoked_with = 'example'
        self.bot.invoke = AsyncMock()
        self.assertTrue(await self.cog.process(self.ctx))
        self.bot.invoke.assert_awaited_once_with(self.ctx)
        self.assertEqual(self.ctx.command.name, 'existing')
        self.ctx.send.assert_awaited_once()  # only configuration confirmation

    async def test_moderation_block_ignores_custom_response_and_alias(self):
        await CustomCommands.cc_add.callback(self.cog, self.ctx, 'hello', response='Hello')
        await CustomCommands.alias_add.callback(self.cog, self.ctx, 'greet', 'hello')
        self.assertIsNone(await self.policy.set_moderation_command(1, 'greet', True))
        self.ctx.send.reset_mock()
        for name in ('hello', 'greet'):
            self.ctx.invoked_with = name
            self.assertTrue(await self.cog.process(self.ctx))
            self.ctx.send.assert_not_awaited()
        await self.policy.set_moderation_command(1, 'hello', False)
        self.assertTrue(await self.cog.process(self.ctx))
        self.ctx.send.assert_awaited_once()

    async def test_cannot_override_existing_command_or_manage_without_permission(self):
        await CustomCommands.cc_add.callback(self.cog, self.ctx, 'existing', response='test')
        self.assertNotIn((1, 'existing'), self.cog.responses)
        self.author.guild_permissions = discord.Permissions.none()
        for group in (self.cog.cc, self.cog.alias):
            for child in group.commands:
                with self.assertRaises(commands.MissingPermissions):
                    await child.checks[0](self.ctx)
