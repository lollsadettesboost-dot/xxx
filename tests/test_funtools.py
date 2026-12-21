import ipaddress
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from cogs.funtools import FunTools
from utils.catalog import CATEGORIES
from utils.funtools import FUN_TEXT_COMMANDS, GENERATOR_COMMANDS, user_fun


class GeneratorTests(unittest.TestCase):
    def test_all_generators_return_text(self):
        for name, (_, generator) in GENERATOR_COMMANDS.items():
            with self.subTest(command=name):
                self.assertTrue(generator())
                self.assertIsInstance(generator(), str)

    def test_fun_text_and_user_commands(self):
        self.assertEqual(FUN_TEXT_COMMANDS['zodiac'][1]('03-21'), 'Aries')
        self.assertEqual(FUN_TEXT_COMMANDS['zodiac'][1]('12-25'), 'Capricorn')
        with self.assertRaises(ValueError):
            FUN_TEXT_COMMANDS['zodiac'][1]('02-30')
        with self.assertRaises(ValueError):
            FUN_TEXT_COMMANDS['horoscope'][1]('unknown')
        with self.assertRaises(ValueError):
            FUN_TEXT_COMMANDS['rpsls'][1]('unknown')
        self.assertEqual(FUN_TEXT_COMMANDS['nameaesthetic'][1]('abc'), 'a b c')
        with self.assertRaises(ValueError):
            FUN_TEXT_COMMANDS['choose'][1]('only one')
        self.assertIn(FUN_TEXT_COMMANDS['choose'][1]('a | b'), ('I choose: **a**', 'I choose: **b**'))
        target = SimpleNamespace(id=123, display_name='Example')
        self.assertEqual(user_fun('powerlevel', target), user_fun('powerlevel', target))
        self.assertIn('For fun only', user_fun('iq', target))

    def test_generated_values_have_expected_formats(self):
        self.assertEqual(uuid.UUID(GENERATOR_COMMANDS['uuid'][1]()).version, 4)
        self.assertTrue(ipaddress.ip_address(GENERATOR_COMMANDS['randomip'][1]()).is_private)
        self.assertRegex(GENERATOR_COMMANDS['hexcolor'][1](), r'^#[0-9a-f]{6}$')
        self.assertRegex(GENERATOR_COMMANDS['macaddress'][1](), r'^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$')
        self.assertRegex(GENERATOR_COMMANDS['licenseplate'][1](), r'^[A-Z]{3}-[0-9]{4}$')
        self.assertIn('||', GENERATOR_COMMANDS['riddle'][1]())


class GeneratorCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_countdown_edits_one_message(self):
        message = SimpleNamespace(edit=AsyncMock())
        ctx = SimpleNamespace(send=AsyncMock(return_value=message))
        with patch('cogs.funtools.asyncio.sleep', AsyncMock()):
            await FunTools.countdown.callback(None, ctx, 2)
        ctx.send.assert_awaited_once()
        self.assertEqual(message.edit.await_count, 2)
        self.assertIn('GO!', str(message.edit.await_args.kwargs['view'].to_components()))

    async def test_registration_response_and_unload(self):
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none())
        cog = FunTools(bot)
        ctx = SimpleNamespace(send=AsyncMock())
        await bot.get_command('randomword').callback(ctx)
        card = ctx.send.await_args.kwargs['view'].to_components()[0]
        self.assertIsNone(card['accent_color'])
        self.assertIn('Choose a word', str(card))
        self.assertIn('randomword', CATEGORIES['Misc'][2]['Generators'])
        self.assertIsNotNone(bot.get_command('zodiac'))
        self.assertIsNotNone(bot.get_command('luckynumber'))
        await cog.cog_unload()
        self.assertIsNone(bot.get_command('randomword'))
        await bot.close()

    async def test_lipsum_limits_paragraphs(self):
        ctx = SimpleNamespace(send=AsyncMock())
        await FunTools.lipsum.callback(SimpleNamespace(), ctx, paragraphs=20)
        content = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Lorem ipsum', content)
        self.assertLess(len(content), 5000)


class DiceAndPollTests(unittest.IsolatedAsyncioTestCase):
    async def test_roll_and_number_show_actual_range_and_result(self):
        ctx = SimpleNamespace(send=AsyncMock())
        with patch('cogs.funtools.random.randint', return_value=3):
            await FunTools.roll.callback(None, ctx, 6)
            self.assertIn('`3`', str(ctx.send.await_args.kwargs['view'].to_components()))
            self.assertIn('`d6`', str(ctx.send.await_args.kwargs['view'].to_components()))
            await FunTools.number.callback(None, ctx, 1, 5)
            self.assertIn('`1`–`5`', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_dice_limits_and_result(self):
        ctx = SimpleNamespace(send=AsyncMock())
        await FunTools.dice.callback(None, ctx, '2d1')
        self.assertIn('[1, 1]', str(ctx.send.await_args.kwargs['view'].to_components()))
        await FunTools.dice.callback(None, ctx, '21d6')
        self.assertIn('1–20', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_quickpoll_is_sent_once(self):
        message = SimpleNamespace(add_reaction=AsyncMock())
        ctx = SimpleNamespace(send=AsyncMock(return_value=message))
        await FunTools.quickpoll.callback(None, ctx, question='Ready?')
        ctx.send.assert_awaited_once()
        self.assertEqual(message.add_reaction.await_count, 2)

    async def test_password_is_sent_privately(self):
        user = SimpleNamespace(send=AsyncMock())
        ctx = SimpleNamespace(author=user, guild=SimpleNamespace(id=1), send=AsyncMock())
        await FunTools.password.callback(None, ctx, 16)
        user.send.assert_awaited_once()
        ctx.send.assert_awaited_once()
        self.assertNotIn('Generated password:', str(ctx.send.await_args.kwargs['view'].to_components()))
