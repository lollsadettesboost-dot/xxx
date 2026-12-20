import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from cogs.mathtools import MathTools
from utils.catalog import CATEGORIES
from utils.mathtools import MATH_COMMANDS


class MathOperationTests(unittest.TestCase):
    def test_calculations_and_conversions(self):
        cases = [
            ('percent', '1 4', '1 is 25.00% of 4.'),
            ('percentchange', '100 125', '+25.00% change.'),
            ('average', '1, 2, 3', '2.000'),
            ('median', '4 1 2 3', '2.5'),
            ('mode', '1 2 2 3 3', '2, 3 (appears 2 times)'),
            ('stddev', '1 2 3', '0.816'),
            ('sum', '1 2 3', '6'),
            ('factorial', '5', '120'),
            ('isprime', '97', 'Prime.'),
            ('isprime', '91', 'Not prime.'),
            ('primefactors', '360', '2 × 2 × 2 × 3 × 3 × 5'),
            ('fibonacci', '6', '0, 1, 1, 2, 3, 5'),
            ('gcd', '-12 18', '6'),
            ('lcm', '12 18', '36'),
            ('sqrt', '9', '3.0000'),
            ('power', '2 8', '256'),
            ('tip', '100', 'Tip: 15.00\nTotal: 115.00\nPer person: 115.00'),
            ('quadratic', '1 -3 2', 'x = 2.000 or 1.000'),
            ('quadratic', '1 0 1', 'No real roots (discriminant = -4.00).'),
            ('dayofweek', '2024-02-29', 'Thursday'),
            ('daysbetween', '2024-02-28 2024-03-01', '2 days apart.'),
            ('leapyear', '2000', 'Leap year.'),
            ('leapyear', '1900', 'Not a leap year.'),
            ('compoundinterest', '100 10 2', 'Total: 121.00 · Interest: 21.00'),
            ('simpleinterest', '100 10 2', 'Total: 120.00 · Interest: 20.00'),
            ('romanencode', '1994', 'MCMXCIV'),
            ('romandecode', 'MCMXCIV', '1994'),
            ('triangle', '3 4 5', 'Area: 6.000 · Perimeter: 12.00'),
            ('triangle', '1 2 3', 'Not a valid triangle.'),
            ('circle', '1', 'Area: 3.142\nCircumference: 6.283'),
            ('pythagorean', '3 4', '5.000'),
            ('km2mi', '10', '6.214'),
            ('f2celsius', '32', '0.0'),
            ('celsius2kelvin', '0', '273.15'),
            ('bytes2human', '1024', '1.00 KB'),
            ('seconds2human', '90061', '1d 1h 1m 1s'),
            ('dec2bin', '10', '1010'),
            ('bin2dec', '1010', '10'),
            ('dec2hex', '255', '0xff'),
            ('hex2dec', '0xff', '255'),
            ('dec2oct', '8', '0o10'),
            ('oct2dec', '0o10', '8'),
            ('text2hex', 'Hi', '48 69'),
            ('hex2text', '48 69', 'Hi'),
        ]
        for name, text, expected in cases:
            with self.subTest(command=name, text=text):
                self.assertEqual(MATH_COMMANDS[name][1](text), expected)

    def test_invalid_inputs_are_rejected(self):
        cases = [('percent', '1 0'), ('sqrt', '-1'), ('factorial', '501'),
                 ('primefactors', '1'), ('fibonacci', '61'), ('tip', '10 15 0'),
                 ('quadratic', '0 1 2'), ('dayofweek', '2024-02-30'),
                 ('bin2dec', '012'), ('hex2text', 'abc')]
        for name, text in cases:
            with self.subTest(command=name), self.assertRaises(ValueError):
                MATH_COMMANDS[name][1](text)


class MathCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_response_and_unload(self):
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none())
        cog = MathTools(bot)
        command = bot.get_command('percent')
        ctx = SimpleNamespace(send=AsyncMock())
        await command.callback(ctx, text='1 4')
        self.assertIn('25.00%', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.assertIn('percent', CATEGORIES['Misc'][2]['Math & Conversions'])
        await cog.cog_unload()
        self.assertIsNone(bot.get_command('percent'))
        await bot.close()
