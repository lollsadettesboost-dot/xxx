from discord.ext import commands
from utils import db


class NotAntinukeAdmin(commands.CheckFailure):
    pass


class CommandDisabledHere(commands.CheckFailure):
    pass


class ModerationCommandDisabled(CommandDisabledHere):
    pass


class IgnoredCommandUser(commands.CheckFailure):
    pass


async def is_extraowner(guild_id, user_id) -> bool:
    return bool(await db.fetchone("SELECT 1 FROM extraowners WHERE guild_id=? AND user_id=?", guild_id, user_id))


def owner_or_extraowner():
    async def predicate(ctx):
        if ctx.guild and (ctx.author.id == ctx.guild.owner_id or await is_extraowner(ctx.guild.id, ctx.author.id)):
            return True
        raise NotAntinukeAdmin("Only the server owner or an extra owner can use this command.")
    return commands.check(predicate)


def server_owner():
    async def predicate(ctx):
        if ctx.guild and ctx.author.id == ctx.guild.owner_id:
            return True
        raise NotAntinukeAdmin("Only the server owner can use this command.")
    return commands.check(predicate)
