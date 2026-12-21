"""Small utilities using the current bot's existing data and behavior."""
import datetime
import io
from zoneinfo import ZoneInfoNotFoundError

import discord
from discord import ui
from discord.ext import commands
from cogs.misc import Misc
from utils import db
from utils.timezones import timezone_for
from utils.ui import box, error, success


class SourceShortcuts(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='clearsnipe', aliases=['cs'])
    @commands.guild_only()
    async def clearsnipe(self, ctx):
        ids = {role.id for role in ctx.author.roles}
        rows = await db.fetchall('SELECT role_id FROM ticket_support WHERE guild_id=?', ctx.guild.id)
        if not ctx.author.guild_permissions.manage_messages and not ids.intersection(role_id for (role_id,) in rows):
            raise commands.MissingPermissions(['manage_messages'])
        mod = self.bot.get_cog('Moderation')
        if not mod:
            return await ctx.send(view=error('Moderation tools are unavailable.'))
        mod.snipes.pop(ctx.channel.id, None)
        mod.editsnipes.pop(ctx.channel.id, None)
        await ctx.send(view=success('Snipe cleared.'))

    @commands.command(name='removeafk')
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def removeafk(self, ctx, member: discord.Member):
        misc = self.bot.get_cog('Misc')
        if not misc:
            return await ctx.send(view=error('AFK tools are unavailable.'))
        key = (ctx.guild.id, member.id)
        async with misc.afk_lock(key):
            await db.execute('DELETE FROM afk WHERE guild_id=? AND user_id=?', *key)
            misc.afk.pop(key, None)
            misc._afk_versions.pop(key, None)
        await ctx.send(view=success('AFK status removed.'))

    @commands.command(name='slowmodechannel')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def slowmodechannel(self, ctx, channel: discord.TextChannel, seconds: int):
        if not 0 <= seconds <= 21600:
            return await ctx.send(view=error('Choose 0–21600 seconds.'))
        await channel.edit(slowmode_delay=seconds, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Slowmode set to **{seconds} seconds**.'))

    @commands.command(name='prunedry')
    @commands.guild_only()
    @commands.has_guild_permissions(kick_members=True)
    @commands.bot_has_guild_permissions(kick_members=True)
    async def prunedry(self, ctx, days: int = 7):
        if not 1 <= days <= 30:
            return await ctx.send(view=error('Choose 1–30 days.'))
        count = await ctx.guild.estimate_pruned_members(days=days)
        await ctx.send(view=box(ui.TextDisplay(f'**{count}** members would be pruned after {days} days of inactivity.')))

    @commands.command(name='serverrules')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def serverrules(self, ctx, *, rules: str):
        parts = [item.strip() for item in rules.split('|') if item.strip()]
        if not parts:
            return await ctx.send(view=error('Provide rules separated by `|`.'))
        lines = [f'**{i}.** {rule}' for i, rule in enumerate(parts, 1)]
        await ctx.send(view=box(ui.TextDisplay('### Server Rules\n' + '\n'.join(lines)[:3700])),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='settz')
    async def settz(self, ctx, *, zone: str):
        misc = self.bot.get_cog('Misc')
        if not misc:
            return await ctx.send(view=error('Timezone tools are unavailable.'))
        await Misc.tz_set.callback(misc, ctx, city=zone)

    @commands.group(name='set', invoke_without_command=True, case_insensitive=True)
    async def set_group(self, ctx):
        await ctx.send(view=error('Use `set tz <timezone>`.'))

    @set_group.command(name='tz')
    async def set_tz(self, ctx, *, zone: str):
        await self.settz.callback(self, ctx, zone=zone)

    @commands.command(name='tzlist')
    @commands.guild_only()
    async def tzlist(self, ctx):
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        rows = await db.fetchall('SELECT user_id, zone FROM user_tz ORDER BY zone')
        members = {member.id: member for member in ctx.guild.members}
        lines = []
        for uid, zone in rows:
            if uid not in members:
                continue
            try:
                current = datetime.datetime.now(timezone_for(zone)).strftime('%H:%M %Z')
            except (ZoneInfoNotFoundError, ValueError):
                current = 'unavailable'
            lines.append(f'**{discord.utils.escape_markdown(members[uid].display_name)}** — {zone} ({current})')
        await ctx.send(view=box(ui.TextDisplay('### Server Timezones\n' + ('\n'.join(lines)[:3700] or 'None set.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='shop')
    async def shop(self, ctx):
        await ctx.send(view=box(ui.TextDisplay('The shop is not available yet. Use `work`, `daily` or `crime` to earn coins.')))

    @commands.command(name='cleardm')
    async def cleardm(self, ctx):
        try:
            await ctx.author.send('Discord does not allow bots to delete your direct messages.')
        except discord.HTTPException:
            await ctx.send(view=error('I could not send you a DM.'))

    @commands.command(name='clearhistory')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def clearhistory(self, ctx, user: discord.User):
        """Clear a user's recorded warnings in this server."""
        await db.execute('DELETE FROM warnings WHERE guild_id=? AND user_id=?', ctx.guild.id, user.id)
        await ctx.send(view=success('Warning history cleared.'))

    @commands.command(name='selfpurge')
    @commands.guild_only()
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def selfpurge(self, ctx, amount: int = 10):
        """Delete up to 100 of your own recent messages in this channel."""
        if not 1 <= amount <= 100:
            return await ctx.send(view=error('Choose an amount from 1 to 100.'))
        selected = 0
        def mine(message):
            nonlocal selected
            if message.author.id == ctx.author.id and selected < amount:
                selected += 1
                return True
            return False
        deleted = await ctx.channel.purge(limit=100, check=mine)
        await ctx.send(view=success(f'Deleted **{len(deleted)}** of your messages.'))

    @commands.command(name='botclear')
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def botclear(self, ctx, amount: int = 50):
        """Delete bot messages among the latest 100 messages."""
        if not 1 <= amount <= 100:
            return await ctx.send(view=error('Choose an amount from 1 to 100.'))
        selected = 0
        def is_bot(message):
            nonlocal selected
            if message.author.bot and selected < amount:
                selected += 1
                return True
            return False
        deleted = await ctx.channel.purge(limit=100, check=is_bot)
        await ctx.send(view=success(f'Deleted **{len(deleted)}** bot messages.'))

    @commands.command(name='export')
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True, read_message_history=True)
    @commands.bot_has_permissions(read_message_history=True)
    async def export(self, ctx):
        """Send the latest 100 messages from this channel privately."""
        messages = [message async for message in ctx.channel.history(limit=100, oldest_first=False)]
        lines = [f'[{message.created_at.isoformat()}] {message.author}: {message.content}' for message in reversed(messages)]
        attachment = discord.File(io.BytesIO('\n'.join(lines).encode('utf-8')), filename='chat-export.txt')
        try:
            await ctx.author.send('Your requested channel export is attached.', file=attachment,
                                  allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send you a DM.'))
        finally:
            attachment.close()
        await ctx.send(view=success('Channel export sent by DM.'))


async def setup(bot):
    await bot.add_cog(SourceShortcuts(bot))
