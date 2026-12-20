import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
from cogs.formats import Formats
from utils.texttools import TEXT_COMMANDS


class FormatTests(unittest.IsolatedAsyncioTestCase):
    async def test_format_sends_once_without_mentions(self):
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none())
        cog = Formats(bot)
        ctx = SimpleNamespace(message=SimpleNamespace(delete=AsyncMock()), send=AsyncMock())
        await bot.get_command('bold').callback(ctx, text='Hello @everyone')
        ctx.message.delete.assert_awaited_once()
        ctx.send.assert_awaited_once()
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].everyone)
        self.assertIn('**Hello', str(ctx.send.await_args.kwargs['view'].to_components()))
        await cog.cog_unload()
        await bot.close()

    def test_reverse_and_mock(self):
        self.assertEqual(TEXT_COMMANDS['reverse'][1]('a😀b'), 'b😀a')
        self.assertEqual(TEXT_COMMANDS['mock'][1]('HELLO'), 'hElLo')
