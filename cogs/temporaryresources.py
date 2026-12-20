"""Persistent temporary roles and channels."""
import asyncio
import logging
import sqlite3
import time

import discord
from discord.ext import commands, tasks
from cogs.rolecontrols import can_manage_member, can_manage_role
from utils import db, timeparse
from utils.ui import error, success


class TemporaryResources(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.executescript('''
          CREATE TABLE IF NOT EXISTS temporary_roles (guild_id INTEGER, user_id INTEGER, role_id INTEGER,
              expires INTEGER NOT NULL, channel_id INTEGER, PRIMARY KEY(guild_id,user_id,role_id));
          CREATE TABLE IF NOT EXISTS temporary_channels (guild_id INTEGER, channel_id INTEGER PRIMARY KEY, expires INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS temporary_role_exclusions (guild_id INTEGER, user_id INTEGER, role_id INTEGER,
              expires INTEGER NOT NULL, PRIMARY KEY(guild_id,user_id,role_id));
        ''')
        await db.conn.commit()
        self.expire.start()

    async def cog_unload(self):
        self.expire.cancel()

    @commands.command(name='temprole')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def temprole(self, ctx, member: discord.Member, role: discord.Role, duration: str):
        seconds = timeparse.parse(duration)
        if seconds is None or not 1 <= seconds <= 2147483647:
            return await ctx.send(view=error('Provide a positive duration, for example `1h` or `2d`.'))
        if not can_manage_member(ctx, member) or not can_manage_role(ctx, role):
            return await ctx.send(view=error('I cannot manage that member or role.'))
        async with self.lock:
            if role in member.roles:
                return await ctx.send(view=error('That member already has this role.'))
            await db.execute('INSERT OR REPLACE INTO temporary_roles VALUES (?, ?, ?, ?, ?)',
                             ctx.guild.id, member.id, role.id, int(time.time()) + seconds, ctx.channel.id)
            try:
                await member.add_roles(role, reason=f'Temporary role requested by {ctx.author}')
            except Exception:
                await db.execute('DELETE FROM temporary_roles WHERE guild_id=? AND user_id=? AND role_id=?', ctx.guild.id, member.id, role.id)
                raise
        await ctx.send(view=success(f'Temporary role added for **{duration}**.'))

    @commands.command(name='tempchannel')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def tempchannel(self, ctx, minutes: int = 60, *, name: str = 'temp-channel'):
        if not 1 <= minutes <= 35791394 or not 1 <= len(name) <= 100:
            return await ctx.send(view=error('Choose a positive duration and a channel name of 1–100 characters.'))
        channel = await ctx.guild.create_text_channel(name, reason=f'Temporary channel requested by {ctx.author}')
        try:
            await db.execute('INSERT INTO temporary_channels VALUES (?, ?, ?)', ctx.guild.id, channel.id, int(time.time()) + minutes * 60)
        except Exception:
            try:
                await channel.delete(reason='Could not save expiration')
            except discord.HTTPException:
                logging.exception('Could not remove an unscheduled temporary channel')
            raise
        await ctx.send(view=success(f'{channel.mention} will expire in **{minutes} minutes**.'))

    @tasks.loop(seconds=30)
    async def expire(self):
        try:
            await self.expire_due()
        except sqlite3.OperationalError as exc:
            if not db.is_busy_error(exc):
                raise
            logging.warning('Temporary resource database busy; expirations will be checked again.')

    @expire.before_loop
    async def before_expire(self):
        await self.bot.wait_until_ready()

    async def expire_due(self):
        now = int(time.time())
        async with self.lock:
            roles = await db.fetchall('SELECT guild_id,user_id,role_id,channel_id FROM temporary_roles WHERE expires<=?', now)
            for guild_id, user_id, role_id, channel_id in roles:
                guild = self.bot.get_guild(guild_id)
                if not guild:
                    continue
                member, role = guild.get_member(user_id), guild.get_role(role_id)
                if member is None and role:
                    try:
                        member = await guild.fetch_member(user_id)
                    except discord.NotFound:
                        member = None
                    except discord.HTTPException:
                        continue
                if member and role and role in member.roles:
                    try:
                        await member.remove_roles(role, reason='Temporary role expired')
                    except discord.HTTPException:
                        continue
                await db.execute('INSERT OR REPLACE INTO temporary_role_exclusions VALUES (?, ?, ?, ?)', guild_id, user_id, role_id, now + 300)
                await db.execute('DELETE FROM temporary_roles WHERE guild_id=? AND user_id=? AND role_id=?', guild_id, user_id, role_id)
                channel = guild.get_channel(channel_id) if channel_id else None
                if channel:
                    try:
                        await channel.send(view=success('A temporary role expired.'), allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        pass
            channels = await db.fetchall('SELECT guild_id,channel_id FROM temporary_channels WHERE expires<=?', now)
            for guild_id, channel_id in channels:
                guild = self.bot.get_guild(guild_id)
                if not guild:
                    continue
                channel = guild.get_channel(channel_id)
                if channel:
                    try:
                        await channel.delete(reason='Temporary channel expired')
                    except discord.NotFound:
                        pass
                    except discord.HTTPException:
                        continue
                await db.execute('DELETE FROM temporary_channels WHERE channel_id=?', channel_id)
            await db.execute('DELETE FROM temporary_role_exclusions WHERE expires<?', now)


async def setup(bot):
    await bot.add_cog(TemporaryResources(bot))
