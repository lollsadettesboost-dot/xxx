"""Keep the bot's Discord identity aligned with its Liability branding."""
import logging
import re

import discord


_LOG = logging.getLogger(__name__)
_NAME = "liability"
_LEGACY_NAME = re.compile("hedwig", re.IGNORECASE)


async def update_identity(bot):
    if bot.user.name != _NAME:
        try:
            await bot.user.edit(username=_NAME)
        except discord.HTTPException as exc:
            _LOG.warning("Unable to update bot username: %s", exc)

    for guild in bot.guilds:
        member = guild.me
        if member is None or not member.nick or not _LEGACY_NAME.search(member.nick):
            continue
        nickname = _LEGACY_NAME.sub(_NAME, member.nick)
        if len(nickname) > 32:
            _LOG.warning("Unable to update bot nickname in guild %s: exceeds 32 characters", guild.id)
            continue
        try:
            await member.edit(nick=nickname, reason="Update bot name to liability")
        except discord.HTTPException as exc:
            _LOG.warning("Unable to update bot nickname in guild %s: %s", guild.id, exc)
