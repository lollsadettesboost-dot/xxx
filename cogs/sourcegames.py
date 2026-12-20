"""More social games and prompts."""
import asyncio
import random
import time

import discord
from discord import ui
from discord.ext import commands

from utils.ui import ACCENT, box, error

WINS = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
PROMPTS = {
    'wyr': ('Would you rather', ('Be able to fly or be invisible?', 'Live without music or without TV?', 'Be a superhero or a wizard?', 'Have no internet or no phone?')),
    'neverhaveiever': ('Never have I ever', ('Lied to get out of trouble', 'Stayed up more than 24 hours', 'Sent a text to the wrong person', 'Eaten something off the floor')),
    'truthordare': ('Truth or dare', ('Truth: What is your biggest fear?', 'Truth: What is your most embarrassing moment?', 'Dare: Speak in an accent for two minutes', 'Dare: Do ten pushups')),
}


class TicTacToe(ui.LayoutView):
    def __init__(self, first, second):
        super().__init__(timeout=60)
        self.players = (first, second)
        self.turn = 0
        self.board = [None] * 9
        self.guard = asyncio.Lock()
        self.message = None
        self.render()

    def render(self, ending=None):
        self.clear_items()
        heading = ending or f'<@{self.players[self.turn]}>\'s turn ({"X" if self.turn == 0 else "O"})'
        children = [ui.TextDisplay(f'### Tic Tac Toe\n{heading}')]
        for row_number in range(3):
            row = ui.ActionRow()
            for column in range(3):
                position = row_number * 3 + column
                value = self.board[position]
                button = ui.Button(label=value or '\u200b', style=discord.ButtonStyle.secondary,
                                   disabled=bool(value or ending), custom_id=f'ttt:{position}')
                async def choose(interaction, cell=position):
                    async with self.guard:
                        if interaction.user.id != self.players[self.turn]:
                            return await interaction.response.send_message('It is not your turn.', ephemeral=True)
                        if self.board[cell] or self.is_finished():
                            return await interaction.response.send_message('That position is unavailable.', ephemeral=True)
                        symbol = 'X' if self.turn == 0 else 'O'
                        self.board[cell] = symbol
                        won = any(all(self.board[index] == symbol for index in line) for line in WINS)
                        ending = f'<@{interaction.user.id}> wins!' if won else "It\'s a draw!" if all(self.board) else None
                        if ending:
                            self.stop()
                        else:
                            self.turn = 1 - self.turn
                        self.render(ending)
                        await interaction.response.edit_message(view=self, allowed_mentions=discord.AllowedMentions.none())
                button.callback = choose
                row.add_item(button)
            children.append(row)
        self.add_item(ui.Container(*children, accent_colour=ACCENT))

    async def on_timeout(self):
        if self.message:
            self.render('Game timed out.')
            try:
                await self.message.edit(view=self, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass


class SourceGames(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_guesses = set()

    @commands.command(name='tictactoe', aliases=['ttt'])
    async def tictactoe(self, ctx, target: discord.Member):
        """Play tic tac toe against another member."""
        if target.bot or target.id == ctx.author.id:
            return await ctx.send(view=error('Choose another human player.'))
        view = TicTacToe(ctx.author.id, target.id)
        view.message = await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='numberguess', aliases=['guess'])
    async def numberguess(self, ctx):
        """Guess a number from 1 to 100 in ten seconds."""
        key = (ctx.channel.id, ctx.author.id)
        if key in self.active_guesses:
            return await ctx.send(view=error('You already have a game in this channel.'))
        self.active_guesses.add(key)
        secret = random.randint(1, 100)
        try:
            await ctx.send(view=box(ui.TextDisplay('Guess a number from 1 to 100. You have 10 seconds and 5 guesses.')))
            deadline = time.monotonic() + 10
            for _ in range(5):
                try:
                    msg = await self.bot.wait_for('message', timeout=max(0.01, deadline - time.monotonic()),
                                                  check=lambda m: m.author.id == ctx.author.id and m.channel.id == ctx.channel.id and m.content.isdecimal())
                except asyncio.TimeoutError:
                    break
                number = int(msg.content)
                if number == secret:
                    return await ctx.send(view=box(ui.TextDisplay(f'Correct! The number was **{secret}**.')))
                await ctx.send(view=box(ui.TextDisplay('Higher!' if number < secret else 'Lower!')))
                if time.monotonic() >= deadline:
                    break
            await ctx.send(view=box(ui.TextDisplay(f'Game over! The number was **{secret}**.')))
        finally:
            self.active_guesses.discard(key)

    @commands.command(name='wyr')
    async def wyr(self, ctx):
        """Ask a would-you-rather question."""
        message = await self.prompt(ctx, 'wyr')
        try:
            await message.add_reaction('1️⃣')
            await message.add_reaction('2️⃣')
        except discord.HTTPException:
            pass

    @commands.command(name='neverhaveiever', aliases=['nhie'])
    async def neverhaveiever(self, ctx):
        """Ask a never-have-I-ever question."""
        await self.prompt(ctx, 'neverhaveiever')

    @commands.command(name='truthordare', aliases=['tod'])
    async def truthordare(self, ctx):
        """Choose a truth or dare."""
        await self.prompt(ctx, 'truthordare')

    async def prompt(self, ctx, name):
        title, choices = PROMPTS[name]
        return await ctx.send(view=box(ui.TextDisplay(f'### {title}\n{random.choice(choices)}')))

    @commands.command(name='slots')
    async def slots(self, ctx):
        """Spin a slot machine for fun."""
        symbols = random.choices(('🍒', '🍋', '🍇', '🔔', '⭐', '7️⃣'), k=3)
        await ctx.send(view=box(ui.TextDisplay(' | '.join(symbols) + ('\n**Jackpot!**' if len(set(symbols)) == 1 else '\nTry again!'))))

    @commands.command(name='team', extras={'usage': 'team <size> <members...>'})
    @commands.guild_only()
    async def team(self, ctx, size: int, *members: discord.Member):
        """Randomly split mentioned members into teams."""
        unique = list(dict.fromkeys(member.id for member in members))
        if size < 1 or len(unique) < size:
            return await ctx.send(view=error('Provide a positive size and enough different members.'))
        random.shuffle(unique)
        lines = [f'**Team {i // size + 1}:** ' + ', '.join(f'<@{member_id}>' for member_id in unique[i:i + size])
                 for i in range(0, len(unique), size)]
        await ctx.send(view=box(ui.TextDisplay('\n'.join(lines)[:3800])), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SourceGames(bot))
