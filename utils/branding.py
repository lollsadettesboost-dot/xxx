"""Keep the bot's Discord identity aligned with its Liability branding."""
import logging
import re

import discord


_LOG = logging.getLogger(__name__)
_NAME = "liability"


async def update_identity(bot):
    previous_name = bot.user.name
    if previous_name != _NAME:
        try:
            await bot.user.edit(username=_NAME)
        except discord.HTTPException as exc:
            _LOG.warning("Unable to update bot username: %s", exc)

    if previous_name.casefold() == _NAME.casefold():
        return
    previous = re.compile(re.escape(previous_name), re.IGNORECASE)
    for guild in bot.guilds:
        member = guild.me
        if member is None or not member.nick or not previous.search(member.nick):
            continue
        nickname = previous.sub(_NAME, member.nick)
        if len(nickname) > 32:
            _LOG.warning("Unable to update bot nickname in guild %s: exceeds 32 characters", guild.id)
            continue
        try:
            await member.edit(nick=nickname, reason="Update bot name to liability")
        except discord.HTTPException as exc:
            _LOG.warning("Unable to update bot nickname in guild %s: %s", guild.id, exc)
