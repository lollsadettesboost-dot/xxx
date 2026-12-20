"""Disboard bump reminders."""
import asyncio
import time

import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.ui import box, error, success

DISBOARD_BOT_ID = 302050872383242240


class BumpReminder(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS bump_reminders (
            guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL,
            due INTEGER, sent INTEGER NOT NULL DEFAULT 0)''')
        await db.conn.commit()
        self.ticker.start()

    async def cog_unload(self):
        self.ticker.cancel()

    async def configure(self, ctx, channel):
        perms = channel.permissions_for(ctx.guild.me)
        if not perms.view_channel or not perms.send_messages:
            return await ctx.send(view=error('I cannot send messages in that channel.'))
        async with self.lock:
            await db.execute('''INSERT INTO bump_reminders (guild_id, channel_id) VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id''', ctx.guild.id, channel.id)
        await ctx.send(view=success(f'Bump reminders will be sent in {channel.mention}.'))

    @commands.command(name='bumpchannel', extras={'perm': 'Manage Server', 'usage': 'bumpchannel <channel>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def bumpchannel(self, ctx, channel: discord.TextChannel):
        """Set the channel for bump reminders."""
        await self.configure(ctx, channel)

    @commands.command(name='bumpreminder', extras={'usage': 'bumpreminder [channel]'})
    @commands.guild_only()
    async def bumpreminder(self, ctx, channel: discord.TextChannel = None):
        """Show or set the channel for bump reminders."""
        if channel:
            if not ctx.author.guild_permissions.manage_guild:
                return await ctx.send(view=error('You need Manage Server to change the channel.'))
            return await self.configure(ctx, channel)
        row = await db.fetchone('SELECT channel_id FROM bump_reminders WHERE guild_id=?', ctx.guild.id)
        text = f'Reminders are set to <#{row[0]}>.' if row else 'Bump reminders are not configured.'
        await ctx.send(view=box(ui.TextDisplay(text)))

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or message.author.id != DISBOARD_BOT_ID:
            return
        if not any('Bump done' in (embed.description or '') for embed in message.embeds):
            return
        async with self.lock:
            await db.execute('UPDATE bump_reminders SET due=?, sent=0 WHERE guild_id=?', int(time.time()) + 7200, message.guild.id)

    @tasks.loop(seconds=60)
    async def ticker(self):
        async with self.lock:
            rows = await db.fetchall('SELECT guild_id, channel_id, due FROM bump_reminders WHERE sent=0 AND due IS NOT NULL AND due<=?', int(time.time()))
            for guild_id, channel_id, due in rows:
                guild = self.bot.get_guild(guild_id)
                channel = guild and guild.get_channel(channel_id)
                if not channel:
                    continue
                try:
                    await channel.send(view=box(ui.TextDisplay('It is time to **bump** the server! Use `/bump` now.')),
                                       allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    continue
                await db.execute('UPDATE bump_reminders SET sent=1 WHERE guild_id=? AND due=?', guild_id, due)

    @ticker.before_loop
    async def before_ticker(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(BumpReminder(bot))
