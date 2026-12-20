import logging
import math
import discord
from discord.ext import commands
from utils.checks import PremiumRequired, NotAntinukeAdmin, CommandDisabledHere, IgnoredCommandUser
from discord import ui
from utils.ui import premium_required, error, box
from utils import emojis as E
from cogs.help import command_embed


class Errors(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_command_error(self, ctx, err):
        err = getattr(err, "original", err)
        if isinstance(err, commands.CommandNotFound):
            return
        if isinstance(err, IgnoredCommandUser):
            return
        if ctx.cog and ctx.cog.qualified_name == "DevPanel":
            if isinstance(err, commands.NotOwner):
                return  # non-developers ko chup-chaap ignore
            if isinstance(err, commands.DisabledCommand):
                return await ctx.send(view=error("ENABLE_DEV_EXEC is off in .env"))
        if isinstance(err, PremiumRequired):
            return await ctx.send(view=premium_required())
        if isinstance(err, NotAntinukeAdmin):
            return await ctx.send(view=error(str(err)))
        if isinstance(err, CommandDisabledHere):
            return await ctx.send(view=error("That command is disabled in this server."))
        if isinstance(err, commands.CommandOnCooldown):
            return await ctx.send(view=error(f"Try again in **{math.ceil(err.retry_after)} seconds**."))
        if isinstance(err, commands.UserInputError):
            # MissingRequiredArgument, BadArgument, BadUnionArgument, TooManyArguments, quote errors, etc.
            # jis command ko argument chahiye aur nahi mila/galat mila - usko poora "Command: ..." help embed dikhao
            if ctx.command is not None:
                return await ctx.send(embed=command_embed(ctx, ctx.command))
            return
        if isinstance(err, commands.MissingPermissions):
            perms = ", ".join(p.replace("_", " ").title() for p in err.missing_permissions)
            return await ctx.send(view=error(f"You need **{perms}** permission to use this command."))
        if isinstance(err, commands.BotMissingPermissions):
            perms = ", ".join(p.replace("_", " ").title() for p in err.missing_permissions)
            return await ctx.send(view=error(f"I need **{perms}** permission for this."))
        if isinstance(err, commands.NoPrivateMessage):
            return
        logging.error("[error] %s", ctx.command, exc_info=err)
        if ctx.cog and ctx.cog.qualified_name == "DevPanel":  # developer ko asli error dikhao
            from cogs.devpanel import redact
            text = redact(str(err))[:1500]
            return await ctx.send(view=error(f"`{type(err).__name__}`: {text}"),
                                  allowed_mentions=discord.AllowedMentions.none())
        await ctx.send(view=error("Something went wrong while running this command."))


async def setup(bot):
    await bot.add_cog(Errors(bot))
