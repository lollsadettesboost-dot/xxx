import os
import time
from discord.ext import commands
from utils import db


class PremiumRequired(commands.CheckFailure):
    pass


class NotAntinukeAdmin(commands.CheckFailure):
    pass


class CommandDisabledHere(commands.CheckFailure):
    pass


class IgnoredCommandUser(commands.CheckFailure):
    pass


async def guild_has_premium(guild_id: int) -> bool:
    row = await db.fetchone("SELECT expires FROM premium WHERE guild_id=?", guild_id)
    return bool(row) and (row[0] == 0 or row[0] > time.time())


def premium(flag_env: str | None = None):
    async def predicate(ctx):
        if flag_env and os.getenv(flag_env, "true").lower() != "true":
            return True
        if ctx.guild and await guild_has_premium(ctx.guild.id):
            return True
        raise PremiumRequired()
    return commands.check(predicate)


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
