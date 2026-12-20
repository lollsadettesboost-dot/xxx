"""Anonymous server confessions."""
import asyncio

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success


class Confessions(commands.Cog):
    def __init__(self):
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS confession_settings (
            guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 0)''')
        await db.conn.commit()

    @commands.command(name='confessions', extras={'perm': 'Manage Server', 'usage': 'confessions <channel|off>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def confessions(self, ctx, target: str):
        """Set or disable the confession channel."""
        if target.lower() == 'off':
            async with self.lock:
                await db.execute('DELETE FROM confession_settings WHERE guild_id=?', ctx.guild.id)
            return await ctx.send(view=success('Confessions disabled.'))
        try:
            channel = await commands.TextChannelConverter().convert(ctx, target)
        except commands.BadArgument:
            return await ctx.send(view=error('Choose a text channel or `off`.'))
        perms = channel.permissions_for(ctx.guild.me)
        if not perms.view_channel or not perms.send_messages:
            return await ctx.send(view=error('I cannot send messages in that channel.'))
        async with self.lock:
            await db.execute('''INSERT INTO confession_settings (guild_id, channel_id) VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id''', ctx.guild.id, channel.id)
        await ctx.send(view=success(f'Confessions will be sent in {channel.mention}.'))

    @commands.command(name='confess', extras={'usage': 'confess <message>'})
    @commands.guild_only()
    async def confess(self, ctx, *, text: str):
        """Submit an anonymous confession."""
        if not text.strip() or len(text) > 3000:
            return await ctx.send(view=error('Enter a confession of at most 3,000 characters.'))
        async with self.lock:
            row = await db.fetchone('SELECT channel_id, count FROM confession_settings WHERE guild_id=?', ctx.guild.id)
            channel = ctx.guild.get_channel(row[0]) if row else None
            if not channel:
                return await ctx.send(view=error('Confessions are not configured.'))
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                return await ctx.send(view=error('I could not remove your command, so the confession was not posted.'))
            try:
                await channel.send(view=box(ui.TextDisplay(f'### Anonymous Confession #{row[1] + 1}\n{text}')),
                                   allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                try:
                    await ctx.author.send('I could not post your confession.', allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass
                return
            await db.execute('UPDATE confession_settings SET count=count+1 WHERE guild_id=?', ctx.guild.id)
        try:
            await ctx.author.send('Your confession was submitted anonymously.', allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass


async def setup(bot):
    await bot.add_cog(Confessions())
