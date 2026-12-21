import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands
from discord.gateway import DiscordWebSocket

from cogs.help import Help
from cogs.devpanel import DevPanel
from cogs.utility import Utility
from utils.mobile_presence import enable_mobile_presence


class PresenceAndCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_mobile_gateway_changes_only_identify_for_this_bot(self):
        send = AsyncMock()
        with patch.object(DiscordWebSocket, 'send_as_json', send):
            bot = SimpleNamespace(_connection=SimpleNamespace())
            enable_mobile_presence(bot)
            enable_mobile_presence(bot)
            ws = SimpleNamespace(IDENTIFY=2, _connection=bot._connection)
            original = {'op': 2, 'd': {'properties': {'browser': 'discord.py', 'device': 'discord.py', 'os': 'linux'}}}
            await DiscordWebSocket.send_as_json(ws, original)
            actual = send.await_args.args[1]
            self.assertEqual(actual['d']['properties']['browser'], 'Discord Android')
            self.assertEqual(actual['d']['properties']['device'], 'Discord Android')
            self.assertEqual(original['d']['properties']['browser'], 'discord.py')
            other = SimpleNamespace(IDENTIFY=2, _connection=SimpleNamespace())
            await DiscordWebSocket.send_as_json(other, original)
            self.assertEqual(send.await_args.args[1], original)
            heartbeat = {'op': 1, 'd': 1}
            await DiscordWebSocket.send_as_json(ws, heartbeat)
            self.assertEqual(send.await_args.args[1], heartbeat)

    async def test_help_is_prefix_command_only(self):
        self.assertIsInstance(Help.help, commands.Command)
        self.assertNotIsInstance(Help.help, commands.HybridCommand)

    async def test_imported_application_emoji_keeps_its_name(self):
        bot = SimpleNamespace(fetch_application_emojis=AsyncMock(return_value=[]),
                              create_application_emoji=AsyncMock())
        status = SimpleNamespace(edit=AsyncMock())
        ctx = SimpleNamespace(send=AsyncMock(return_value=status))
        read = AsyncMock(return_value=b'image')
        with patch('cogs.devpanel.card', return_value=None), patch('cogs.devpanel.asyncio.sleep', new_callable=AsyncMock):
            await DevPanel(bot).upload(ctx, [('custom_help', read)])
        bot.create_application_emoji.assert_awaited_once_with(name='custom_help', image=b'image')

    async def test_repeated_message_is_processed_only_once(self):
        with patch.dict(os.environ, {'TOKEN': 'dummy'}, clear=False):
            import main
            bot = main.Liability()
            first = SimpleNamespace(id=101, author=SimpleNamespace(bot=False))
            second = SimpleNamespace(id=102, author=SimpleNamespace(bot=False))
            with patch.object(bot, 'process_commands', new_callable=AsyncMock) as process:
                await bot.on_message(first)
                await bot.on_message(first)
                await bot.on_message(second)
                self.assertEqual(process.await_count, 2)
                self.assertEqual([call.args[0].id for call in process.await_args_list], [101, 102])
            await bot.close()

    async def test_custom_dispatch_never_invokes_a_second_time(self):
        with patch.dict(os.environ, {'TOKEN': 'dummy'}, clear=False):
            import main
            bot = main.Liability()
            message = SimpleNamespace(author=SimpleNamespace(bot=False), guild=object())
            ctx = SimpleNamespace(prefix=',', command=None, invoked_with='test', view=SimpleNamespace(buffer=',test', index=5))
            custom = SimpleNamespace(process=AsyncMock(return_value=True))
            with patch.object(bot, 'get_context', AsyncMock(return_value=ctx)), \
                    patch.object(bot, 'get_cog', return_value=custom), \
                    patch.object(bot, 'invoke', AsyncMock()) as invoke:
                await bot.process_commands(message)
                custom.process.assert_awaited_once_with(ctx)
                invoke.assert_not_awaited()
                ctx.command = object()
                await bot.process_commands(message)
                self.assertEqual(custom.process.await_count, 1)
                invoke.assert_awaited_once_with(ctx)
            await bot.close()

    async def test_source_shortcut_is_routed_once_through_normal_invocation(self):
        with patch.dict(os.environ, {'TOKEN': 'dummy'}, clear=False):
            import main
            bot = main.Liability()
            original, routed = object(), object()
            message = SimpleNamespace(author=SimpleNamespace(bot=False), guild=object())
            text = ',clear 12'
            ctx = SimpleNamespace(prefix=',', command=original, invoked_with='clear',
                                  view=SimpleNamespace(buffer=text, index=len(',clear')))
            with patch.object(bot, 'get_context', AsyncMock(return_value=ctx)), \
                    patch.object(bot, 'get_command', return_value=routed) as lookup, \
                    patch.object(bot, 'get_cog', return_value=None), \
                    patch.object(bot, 'invoke', AsyncMock()) as invoke:
                await bot.process_commands(message)
                lookup.assert_called_once_with('purge')
                self.assertIs(ctx.command, routed)
                invoke.assert_awaited_once_with(ctx)
            await bot.close()

    async def test_invite_fallback_does_not_request_slash_commands(self):
        user = SimpleNamespace(id=123, name='bot', display_avatar=SimpleNamespace(url='https://example.com/avatar.png'))
        ctx = SimpleNamespace(send=AsyncMock())
        with patch('cogs.utility.INVITE_URL', 'https://discord.com'):
            await Utility.invite.callback(Utility(SimpleNamespace(user=user)), ctx)
        buttons = [item for item in ctx.send.await_args.kwargs['view'].walk_children()
                   if isinstance(item, discord.ui.Button)]
        url = next(button.url for button in buttons if button.label == 'Invite')
        self.assertIn('scope=bot', url)
        self.assertNotIn('applications.commands', url)

    async def test_startup_clears_global_commands_and_sets_empty_presence(self):
        with patch.dict(os.environ, {'TOKEN': 'dummy'}, clear=False):
            import main
            self.assertNotIn('applications.commands', main.default_invite_url('MTIz.invalid.token'))
            bot = main.Liability()
            self.assertTrue(bot._enable_debug_events)
            @discord.app_commands.command(name='temporary', description='A registered slash command')
            async def temporary(interaction: discord.Interaction):
                pass
            bot.tree.add_command(temporary)
            self.assertEqual(len(bot.tree.get_commands()), 1)
            bot.tree.sync = AsyncMock(return_value=[])
            with patch.object(main.db, 'init', AsyncMock()), patch.object(main.os, 'listdir', return_value=[]):
                await bot.setup_hook()
            bot.tree.sync.assert_awaited_once()
            self.assertEqual(bot.tree.get_commands(), [])
            fake = SimpleNamespace(user=SimpleNamespace(id=42, name='liability'), guilds=[], change_presence=AsyncMock(),
                                   _maintenance_delivery_lock=asyncio.Lock())
            with patch.object(main, 'deliver_results', AsyncMock()):
                await main.Liability.on_ready(fake)
            fake.change_presence.assert_awaited_once_with(status=discord.Status.online, activity=None)
            await bot.close()
