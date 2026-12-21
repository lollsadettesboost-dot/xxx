import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from cogs.texttools import TextTools
from utils.catalog import CATEGORIES
from utils.texttools import TEXT_COMMANDS


class TextOperationTests(unittest.TestCase):
    def test_text_operations(self):
        cases = [
            ('uppercase', 'Hello!', 'HELLO!'),
            ('lowercase', 'Hello!', 'hello!'),
            ('titlecase', "DON'T STOP", "Don't Stop"),
            ('sentencecase', 'HELLO WORLD', 'Hello world'),
            ('snakecase', 'Hello, World!', 'hello_world'),
            ('kebabcase', 'Hello, World!', 'hello-world'),
            ('camelcase', 'hello WORLD', 'helloWorld'),
            ('pascalcase', 'hello WORLD', 'HelloWorld'),
            ('altcase', 'Ab C', 'aB C'),
            ('wordcount', 'one  two', '2 words'),
            ('charcount', 'a b', '3 characters; 2 without spaces'),
            ('vowelcount', 'AbcE', '2 vowels'),
            ('consonantcount', 'AbcE', '2 consonants'),
            ('sentencecount', 'Hi! Okay?', '2 sentences'),
            ('removespaces', ' a \t b ', 'ab'),
            ('removevowels', 'Beautiful', 'Btfl'),
            ('removepunctuation', 'Hello, world!', 'Hello world'),
            ('onlyletters', 'Hi, 42!', 'Hi'),
            ('onlynumbers', 'Hi, 42!', '42'),
            ('rot13', 'Hello!', 'Uryyb!'),
            ('rot47', 'Hello!', 'w6==@P'),
            ('atbash', 'Abc XyZ!', 'Zyx CbA!'),
            ('morse', 'Hi 2', '.... .. / ..---'),
            ('unmorse', '.... .. / ..---', 'HI 2'),
            ('nato', 'AB C', 'Alpha Bravo / Charlie'),
            ('acronym', 'laugh out loud', 'LOL'),
            ('palindrome', 'Never odd or even', 'This is a palindrome.'),
            ('isogram', 'Dermatoglyphics', 'This is an isogram.'),
            ('longestword', 'small larger', 'larger (6 characters)'),
            ('shortestword', 'big small', 'big (3 characters)'),
            ('sortwords', 'pear apple', 'apple pear'),
            ('uniquewords', 'One two one', 'one two'),
            ('wordfreq', 'one two one', 'one — 2\ntwo — 1'),
            ('repeatx', 'hello | 3', 'hello hello hello'),
            ('smallcaps', 'Abz!', 'ᴀʙᴢ!'),
            ('bubbletext', 'a1Z', 'ⓐ①ⓩ'),
            ('reversewords', 'one two three', 'three two one'),
            ('encode', 'hello', 'aGVsbG8='),
            ('decode', 'aGVsbG8=', 'hello'),
            ('binary', 'A😀', '01000001 1101100000111101 1101111000000000'),
            ('ascii', 'hello world', '```\nHELLO WORL\n```'),
            ('uwuify', 'Nana rabbit', 'Nyanya wabbit uwu'),
            ('leet', 'Test', '7357'),
            ('vaporwave', 'Hi!', 'Ｈｉ！'),
            ('tinytext', 'abcq', 'ᵃᵇᶜq'),
        ]
        for name, text, expected in cases:
            with self.subTest(command=name):
                self.assertEqual(TEXT_COMMANDS[name][1](text), expected)

    def test_anagram_and_invalid_repeat(self):
        with self.assertRaises(ValueError):
            TEXT_COMMANDS['decode'][1]('invalid!')
        self.assertIn('are anagrams', TEXT_COMMANDS['anagram'][1]('listen | silent'))
        with self.assertRaises(ValueError):
            TEXT_COMMANDS['anagram'][1]('one')
        for text in ('hi | 0', 'hi | 21', 'hi | nope', '| 2'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                TEXT_COMMANDS['repeatx'][1](text)


class TextCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_output_and_unload(self):
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.none())
        async def existing_command(ctx):
            pass
        existing = commands.Command(existing_command, name='uppercase')
        bot.add_command(existing)
        cog = TextTools(bot)
        self.assertIs(bot.get_command('uppercase'), existing)
        command = bot.get_command('rot13')
        self.assertIsNotNone(command)
        ctx = SimpleNamespace(send=AsyncMock())
        await command.callback(ctx, text='Hello @everyone')
        args = ctx.send.await_args.kwargs
        self.assertFalse(args['allowed_mentions'].everyone)
        self.assertIn('Uryyb', str(args['view'].to_components()))
        self.assertIsNone(args['view'].to_components()[0]['accent_color'])
        self.assertIn(TEXT_COMMANDS['rot13'][0], str(args['view'].to_components()))
        self.assertIn('rot13', CATEGORIES['Misc'][2]['Text Tools'])
        await cog.cog_unload()
        self.assertIs(bot.get_command('uppercase'), existing)
        self.assertIsNone(bot.get_command('rot13'))
        await bot.close()
