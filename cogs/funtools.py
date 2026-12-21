"""Fun generators using the bot's standard response style."""
import random
import asyncio
import re
import secrets
import string

import discord
from discord import ui
from discord.ext import commands

from cogs.texttools import TextTools
from utils.funtools import FUN_TEXT_COMMANDS, GENERATOR_COMMANDS, USER_FUN_COMMANDS, user_fun
from utils.ui import box, error, neutral_box


class FunTools(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.registered = []
        for name, (description, generator) in GENERATOR_COMMANDS.items():
            if bot.get_command(name):
                continue
            self._register(name, description, generator)
        for name, (description, transform) in FUN_TEXT_COMMANDS.items():
            if not bot.get_command(name):
                TextTools._register(self, name, description, transform)
        for name, description in USER_FUN_COMMANDS.items():
            if not bot.get_command(name):
                self._register_user(name, description)

    def _register_user(self, name, description):
        async def run(ctx, target: discord.User = None):
            result = user_fun(name, target or ctx.author)
            await ctx.send(view=neutral_box(ui.TextDisplay(f'### {name.title()}\n-# {description}'), ui.Separator(),
                                            ui.TextDisplay(result[:3500])), allowed_mentions=discord.AllowedMentions.none())
        self.bot.add_command(commands.Command(run, name=name, help=description,
                                              extras={'perm': 'None', 'usage': f'{name} [@user]'}))
        self.registered.append(name)

    def _register(self, name, description, generator):
        async def run(ctx):
            await ctx.send(view=neutral_box(ui.TextDisplay(f'### {name.title()}\n-# {description}'), ui.Separator(),
                                            ui.TextDisplay(str(generator())[:3500])), allowed_mentions=discord.AllowedMentions.none())
        self.bot.add_command(commands.Command(run, name=name, help=description, extras={'perm': 'None', 'usage': name}))
        self.registered.append(name)

    @commands.command(name='hack')
    async def hack(self, ctx, target: discord.User):
        """Show a playful simulated hacking message."""
        name = discord.utils.escape_markdown(target.display_name)
        await ctx.send(view=box(ui.TextDisplay(f'### Hacking Simulation\nPretending to hack **{name}**…\n'
                                                'Access granted! Password: `password123`')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='lipsum', extras={'perm': 'None', 'usage': 'lipsum [paragraphs]'})
    async def lipsum(self, ctx, paragraphs: int = 1):
        """Generate one to five paragraphs of placeholder text."""
        sentences = [
            'Lorem ipsum dolor sit amet, consectetur adipiscing elit',
            'Sed do eiusmod tempor incididunt ut labore et dolore magna aliqua',
            'Ut enim ad minim veniam, quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat',
            'Duis aute irure dolor in reprehenderit in voluptate velit esse cillum dolore eu fugiat nulla pariatur',
        ]
        count = max(1, min(paragraphs, 5))
        content = '\n\n'.join('. '.join(random.sample(sentences, len(sentences))) + '.' for _ in range(count))
        await ctx.send(view=box(ui.TextDisplay(content[:3500])), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='roll', extras={'perm': 'None', 'usage': 'roll [sides]'})
    async def roll(self, ctx, sides: int = 6):
        """Roll a die with the chosen number of sides."""
        if not 1 <= sides <= 1_000_000_000:
            return await ctx.send(view=error('Choose between 1 and 1,000,000,000 sides.'))
        result = random.randint(1, sides)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### 🎲 Roll\n**Result** `{result}`\n**Die** `d{sides}`')))

    @commands.command(name='dice', extras={'perm': 'None', 'usage': 'dice [count]d[sides]'})
    async def dice(self, ctx, notation: str = '1d6'):
        """Roll up to twenty dice using NdN notation."""
        match = re.fullmatch(r'(\d{1,2})[dD](\d{1,10})', notation)
        if not match:
            return await ctx.send(view=error('Use dice notation such as `2d6`.'))
        count, sides = map(int, match.groups())
        if not 1 <= count <= 20 or not 1 <= sides <= 1_000_000_000:
            return await ctx.send(view=error('Choose 1–20 dice and 1–1,000,000,000 sides.'))
        rolls = [random.randint(1, sides) for _ in range(count)]
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### 🎲 Dice\n**Roll** `{notation}`\n'
                                                       f'**Results** {rolls}\n**Total** `{sum(rolls)}`')))

    @commands.command(name='rps', extras={'perm': 'None', 'usage': 'rps <rock|paper|scissors>'})
    async def rps(self, ctx, choice: str):
        """Play rock, paper, scissors."""
        choice = choice.lower()
        beats = {'rock': 'scissors', 'paper': 'rock', 'scissors': 'paper'}
        if choice not in beats:
            return await ctx.send(view=error('Choose rock, paper or scissors.'))
        bot = random.choice(tuple(beats))
        result = "It's a tie!" if choice == bot else 'You win!' if beats[choice] == bot else 'You lose!'
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Rock, paper, scissors\n**You** `{choice}`\n'
                                                       f'**Bot** `{bot}`\n\n**{result}**')))

    @commands.command(name='quickpoll', extras={'perm': 'None', 'usage': 'quickpoll <question>'})
    async def quickpoll(self, ctx, *, question: str):
        """Create a yes-or-no poll."""
        message = await ctx.send(view=box(ui.TextDisplay(f'📊 {question[:3000]}')), allowed_mentions=discord.AllowedMentions.none())
        try:
            await message.add_reaction('👍')
            await message.add_reaction('👎')
        except discord.HTTPException:
            pass

    @commands.command(name='number', extras={'usage': 'number [minimum] [maximum]'})
    async def number(self, ctx, minimum: int = 1, maximum: int = 100):
        """Choose a random number in an inclusive range."""
        if minimum > maximum or max(abs(minimum), abs(maximum)) > 2**53 - 1:
            return await ctx.send(view=error('Choose a valid range.'))
        result = random.randint(minimum, maximum)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Random number\n**Result** `{result}`\n'
                                                       f'**Range** `{minimum}`–`{maximum}`')))

    @commands.command(name='flag', extras={'usage': 'flag <country>'})
    async def flag(self, ctx, *, country: str):
        """Show a flag from the quick country list."""
        flags = {'italy': '🇮🇹', 'usa': '🇺🇸', 'france': '🇫🇷', 'germany': '🇩🇪', 'spain': '🇪🇸',
                 'uk': '🇬🇧', 'japan': '🇯🇵', 'brazil': '🇧🇷', 'canada': '🇨🇦', 'mexico': '🇲🇽'}
        flag = flags.get(country.strip().casefold())
        if not flag:
            return await ctx.send(view=error('Country not found in the quick list.'))
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Country flag\n{flag} **{discord.utils.escape_markdown(country)}**')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='flags')
    async def flags(self, ctx):
        """Guess the country from its flag."""
        flag, name = random.choice((('🇮🇹', 'Italy'), ('🇺🇸', 'USA'), ('🇯🇵', 'Japan'), ('🇧🇷', 'Brazil'),
                                    ('🇩🇪', 'Germany'), ('🇰🇷', 'South Korea'), ('🇪🇸', 'Spain'), ('🇨🇦', 'Canada')))
        await ctx.send(view=box(ui.TextDisplay(f'{flag}\nWhich country is this?\n||{name}||')))

    @commands.command(name='countdown')
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def countdown(self, ctx, count: int = 5):
        """Count down in one message."""
        if not 1 <= count <= 10:
            return await ctx.send(view=error('Choose a count from 1 to 10.'))
        message = await ctx.send(view=box(ui.TextDisplay(f'**{count}**')))
        for number in range(count - 1, -1, -1):
            await asyncio.sleep(1)
            try:
                await message.edit(view=box(ui.TextDisplay(f'**{number}**' if number else '**GO!**')))
            except discord.HTTPException:
                break

    @commands.command(name='ship', extras={'usage': 'ship [user] [user]'})
    async def ship(self, ctx, first: discord.User = None, second: discord.User = None):
        """Get a playful compatibility score."""
        first, second = first or ctx.author, second or ctx.author
        score = random.randint(0, 100)
        bar = '█' * (score // 10) + '░' * (10 - score // 10)
        names = f'{discord.utils.escape_markdown(first.display_name)} · {discord.utils.escape_markdown(second.display_name)}'
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Compatibility\n**{names}**\n{bar} **{score}%**\n-# For fun only.')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='password', extras={'usage': 'password [length]'})
    async def password(self, ctx, length: int = 16):
        """Generate a password and send it privately."""
        if not 1 <= length <= 64:
            return await ctx.send(view=error('Choose a length between 1 and 64.'))
        characters = string.ascii_letters + string.digits + '!@#$%^&*'
        value = ''.join(secrets.choice(characters) for _ in range(length))
        try:
            await ctx.author.send(view=box(ui.TextDisplay(f'Generated password: `{value}`')),
                                  allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send you a DM.'))
        if ctx.guild:
            await ctx.send(view=box(ui.TextDisplay('Password sent by DM.')))

    @commands.command(name='token')
    async def token(self, ctx):
        """Generate a random token-like string."""
        characters = string.ascii_letters + string.digits
        value = ''.join(secrets.choice(characters) for _ in range(32))
        await ctx.send(view=box(ui.TextDisplay(f'`{value}`')), allowed_mentions=discord.AllowedMentions.none())

    async def cog_unload(self):
        for name in self.registered:
            self.bot.remove_command(name)


async def setup(bot):
    await bot.add_cog(FunTools(bot))
