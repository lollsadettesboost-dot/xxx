"""Simple message formatting commands."""
import discord
from discord import ui
from discord.ext import commands

from utils.ui import box, error


class Formats(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.registered = []
        for name, marker in {'bold': '**', 'italic': '*', 'strikethrough': '~~', 'underline': '__', 'spoiler': '||'}.items():
            if not bot.get_command(name):
                self.register(name, marker)

    def register(self, name, marker):
        async def run(ctx, *, text: str):
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass
            await ctx.send(view=box(ui.TextDisplay(f'{marker}{text[:3400]}{marker}')),
                           allowed_mentions=discord.AllowedMentions.none())
        self.bot.add_command(commands.Command(run, name=name, help=f'Format text as {name}.',
                                              extras={'perm': 'None', 'usage': f'{name} <text>'}))
        self.registered.append(name)

    @commands.command(name='codeblock', extras={'usage': 'codeblock <text>'})
    async def codeblock(self, ctx, *, text: str):
        """Send text inside a code block."""
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        text = text.replace('```', '`\u200b``')[:3400]
        await ctx.send(view=box(ui.TextDisplay(f'```\n{text}\n```')), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='repeattext', extras={'usage': 'repeattext <count> <text>'})
    async def repeattext(self, ctx, count: int, *, text: str):
        """Repeat text up to ten times."""
        if not 1 <= count <= 10:
            return await ctx.send(view=error('Choose between 1 and 10 repetitions.'))
        await ctx.send(view=box(ui.TextDisplay('\n'.join([text] * count)[:3500])), allowed_mentions=discord.AllowedMentions.none())

    async def cog_unload(self):
        for name in self.registered:
            self.bot.remove_command(name)


async def setup(bot):
    await bot.add_cog(Formats(bot))
