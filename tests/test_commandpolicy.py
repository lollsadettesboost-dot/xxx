import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord.ext import commands
from cogs.commandpolicy import CommandPolicy
from cogs.errors import Errors
from utils import db
from utils.checks import CommandDisabledHere, IgnoredCommandUser, ModerationCommandDisabled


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

class ModerationPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_directory = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = commands.Bot(command_prefix=',', intents=__import__('discord').Intents.none(), help_command=None)
        @self.bot.command(name='purge', aliases=['delete_messages'])
        async def purge(ctx):
            pass
        self.policy = CommandPolicy(self.bot)
        await self.bot.add_cog(self.policy)
        self.author = SimpleNamespace(id=10, guild_permissions=__import__('discord').Permissions(manage_guild=True))
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name='Server', icon=None), author=self.author,
                                   send=AsyncMock(), command=self.bot.get_command('purge'))

    async def asyncTearDown(self):
        await self.bot.close()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old_directory)
        self.directory.cleanup()

    async def test_panel_and_policy_survive_restart_and_resolve_aliases(self):
        await CommandPolicy.moderation.callback(self.policy, self.ctx)
        components = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Moderation Commands', components)
        self.assertIn('Manage Commands', components)
        await self.policy.set_moderation(1, False)
        with self.assertRaises(CommandDisabledHere):
            await self.policy.check_command(self.ctx)
        await self.policy.set_moderation(1, True)
        self.assertIsNone(await self.policy.set_moderation_command(1, 'delete_messages', True))
        restored = CommandPolicy(self.bot)
        await restored.cog_load()
        self.assertEqual(restored.moderation_custom[1], {'purge'})
        with self.assertRaises(CommandDisabledHere):
            await restored.check_command(self.ctx)
        await restored.cog_unload()

    async def test_moderation_toggle_covers_canonical_names_and_aliases(self):
        @self.bot.command(name='unreact', aliases=['clearreactions'])
        async def unreact(ctx):
            pass
        @self.bot.command(name='fn')
        async def fn(ctx):
            pass
        @self.bot.command(name='mutehistory')
        async def mutehistory(ctx):
            pass
        await self.policy.set_moderation(1, False)
        for name in ('unreact', 'clearreactions', 'fn', 'mutehistory'):
            with self.subTest(name=name), self.assertRaises(CommandDisabledHere):
                self.ctx.command = self.bot.get_command(name)
                await self.policy.check_command(self.ctx)

    async def test_blocked_moderation_commands_are_silent(self):
        self.ctx.cog = None
        for block in ('toggle', 'custom', 'disable'):
            with self.subTest(block=block):
                self.policy.moderation_enabled[1] = block != 'toggle'
                self.policy.moderation_custom[1] = {'purge'} if block == 'custom' else set()
                self.policy.disabled_commands[1] = {'purge'} if block == 'disable' else set()
                self.ctx.command = self.bot.get_command('delete_messages')
                with self.assertRaises(ModerationCommandDisabled) as raised:
                    await self.policy.check_command(self.ctx)
                await Errors(self.bot).on_command_error(self.ctx, raised.exception)
                self.ctx.send.assert_not_awaited()
        self.policy.disabled_commands[1] = set()
        self.assertTrue(await self.policy.check_command(self.ctx))

    async def test_other_disabled_commands_keep_their_existing_response(self):
        @self.bot.command(name='example')
        async def example(ctx):
            pass
        self.policy.disabled_commands[1] = {'example'}
        self.ctx.command = self.bot.get_command('example')
        self.ctx.cog = None
        with self.assertRaises(CommandDisabledHere) as raised:
            await self.policy.check_command(self.ctx)
        self.assertNotIsInstance(raised.exception, ModerationCommandDisabled)
        await Errors(self.bot).on_command_error(self.ctx, raised.exception)
        self.ctx.send.assert_awaited_once()

        self.policy.moderation_custom[1] = {'example'}
        self.ctx.send.reset_mock()
        with self.assertRaises(ModerationCommandDisabled) as raised:
            await self.policy.check_command(self.ctx)
        await Errors(self.bot).on_command_error(self.ctx, raised.exception)
        self.ctx.send.assert_not_awaited()
