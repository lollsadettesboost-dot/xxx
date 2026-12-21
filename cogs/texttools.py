"""Text commands, rendered using the bot's existing Components V2 style."""
import discord
from discord import ui
from discord.ext import commands

from utils.texttools import TEXT_COMMANDS
from utils.ui import error, neutral_box


class TextTools(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.registered = []
        for name, (description, transform) in TEXT_COMMANDS.items():
            if bot.get_command(name):
                continue
            self._register(name, description, transform)

    def _register(self, name, description, transform):
        async def run(ctx, *, text: str):
            try:
                result = str(transform(text)) or '(nothing left)'
            except (ValueError, ArithmeticError) as exc:
                return await ctx.send(view=error(str(exc) or 'Unable to calculate that result.'))
            await ctx.send(view=neutral_box(ui.TextDisplay(f'### {name.title()}\n-# {description}'), ui.Separator(),
                                            ui.TextDisplay(result[:3500])), allowed_mentions=discord.AllowedMentions.none())

        self.bot.add_command(commands.Command(run, name=name, help=description,
                                              extras={'perm': 'None', 'usage': f'{name} <text>'}))
        self.registered.append(name)

    async def cog_unload(self):
        for name in self.registered:
            self.bot.remove_command(name)


async def setup(bot):
    await bot.add_cog(TextTools(bot))
