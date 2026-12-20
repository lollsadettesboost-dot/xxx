"""Optional join-rate protection with reversible channel lockdown."""
import asyncio
import datetime
import time
from collections import defaultdict, deque

import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.ui import box, error, success


class AntiRaid(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.joins = defaultdict(deque)
        self.locks = defaultdict(asyncio.Lock)

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS anti_raid (
                guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
                action TEXT NOT NULL DEFAULT 'kick', threshold INTEGER NOT NULL DEFAULT 10,
                window INTEGER NOT NULL DEFAULT 10, locked_until INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS anti_raid_overwrites (
                guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, previous INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id));
        ''')
        await db.conn.commit()
        self.restore_loop.start()

    async def cog_unload(self):
        self.restore_loop.cancel()

    async def config(self, guild_id):
        row = await db.fetchone('SELECT enabled, action, threshold, window, locked_until FROM anti_raid WHERE guild_id=?', guild_id)
        return row or (0, 'kick', 10, 10, 0)

    async def set_config(self, guild_id, field, value):
        if field not in ('enabled', 'action', 'threshold', 'window', 'locked_until'):
            raise ValueError('Invalid configuration field.')
        await db.execute(f'''INSERT INTO anti_raid (guild_id, {field}) VALUES (?, ?)
                             ON CONFLICT(guild_id) DO UPDATE SET {field}=excluded.{field}''', guild_id, value)

    @commands.group(name='antiraid', invoke_without_command=True, case_insensitive=True,
                    extras={'perm': 'Administrator', 'usage': 'antiraid <on|off|action|threshold|window|status|unlock>'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def antiraid(self, ctx):
        """Show the anti-raid configuration."""
        await self.show_status(ctx)

    async def show_status(self, ctx):
        enabled, action, threshold, window, until = await self.config(ctx.guild.id)
        text = f'Status: **{"Enabled" if enabled else "Disabled"}**\nAction: **{action}**\nThreshold: **{threshold}** joins / **{window}s**\nLockdown: **{"Active" if until else "Inactive"}**'
        await ctx.send(view=box(ui.TextDisplay('### AntiRaid\n' + text)))

    @antiraid.command(name='status', extras={'perm': 'Administrator'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_status(self, ctx):
        """Show anti-raid status."""
        await self.show_status(ctx)

    @antiraid.command(name='on', aliases=['enable'], extras={'perm': 'Administrator'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_on(self, ctx):
        """Enable join-rate protection."""
        _, action, _, _, _ = await self.config(ctx.guild.id)
        perms = ctx.guild.me.guild_permissions
        required = {'kick': 'kick_members', 'ban': 'ban_members', 'mute': 'moderate_members'}[action]
        if not perms.manage_roles or not getattr(perms, required):
            return await ctx.send(view=error('I need Manage Roles and the configured action permission.'))
        await self.set_config(ctx.guild.id, 'enabled', 1)
        await ctx.send(view=success('AntiRaid enabled.'))

    @antiraid.command(name='off', aliases=['disable'], extras={'perm': 'Administrator'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_off(self, ctx):
        """Disable join-rate protection."""
        async with self.locks[ctx.guild.id]:
            await self.set_config(ctx.guild.id, 'enabled', 0)
            self.joins.pop(ctx.guild.id, None)
        await ctx.send(view=success('AntiRaid disabled.'))

    @antiraid.command(name='action', extras={'perm': 'Administrator', 'usage': 'antiraid action <kick|ban|mute>'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_action(self, ctx, action: str):
        """Set the action for members joining during a raid."""
        action = action.lower()
        if action not in ('kick', 'ban', 'mute'):
            return await ctx.send(view=error('Choose kick, ban or mute.'))
        enabled, _, _, _, _ = await self.config(ctx.guild.id)
        required = {'kick': 'kick_members', 'ban': 'ban_members', 'mute': 'moderate_members'}[action]
        if enabled and not getattr(ctx.guild.me.guild_permissions, required):
            return await ctx.send(view=error('I need permission to perform that action.'))
        await self.set_config(ctx.guild.id, 'action', action)
        await ctx.send(view=success(f'AntiRaid action set to **{action}**.'))

    @antiraid.command(name='threshold', extras={'perm': 'Administrator', 'usage': 'antiraid threshold <joins>'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_threshold(self, ctx, count: int):
        """Set the number of joins that triggers protection."""
        if not 1 <= count <= 1000:
            return await ctx.send(view=error('Choose a threshold between 1 and 1,000.'))
        await self.set_config(ctx.guild.id, 'threshold', count)
        await ctx.send(view=success(f'AntiRaid threshold set to **{count}** joins.'))

    @antiraid.command(name='window', extras={'perm': 'Administrator', 'usage': 'antiraid window <seconds>'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_window(self, ctx, seconds: int):
        """Set the join-rate time window."""
        if not 1 <= seconds <= 86400:
            return await ctx.send(view=error('Choose a window between 1 and 86,400 seconds.'))
        await self.set_config(ctx.guild.id, 'window', seconds)
        await ctx.send(view=success(f'AntiRaid window set to **{seconds}s**.'))

    async def lock_channels(self, guild):
        for channel in guild.text_channels:
            overwrite = channel.overwrites_for(guild.default_role)
            previous = overwrite.send_messages
            if previous is False:
                continue
            await db.execute('INSERT OR IGNORE INTO anti_raid_overwrites VALUES (?, ?, ?)', guild.id, channel.id, -1 if previous is None else int(previous))
            overwrite.send_messages = False
            try:
                await channel.set_permissions(guild.default_role, overwrite=overwrite, reason='AntiRaid lockdown')
            except discord.HTTPException:
                await db.execute('DELETE FROM anti_raid_overwrites WHERE guild_id=? AND channel_id=?', guild.id, channel.id)

    async def restore_channels(self, guild):
        rows = await db.fetchall('SELECT channel_id, previous FROM anti_raid_overwrites WHERE guild_id=?', guild.id)
        failed = 0
        for channel_id, previous in rows:
            channel = guild.get_channel(channel_id)
            if channel:
                overwrite = channel.overwrites_for(guild.default_role)
                if overwrite.send_messages is False:
                    overwrite.send_messages = None if previous == -1 else bool(previous)
                    try:
                        await channel.set_permissions(guild.default_role, overwrite=overwrite, reason='AntiRaid lockdown ended')
                    except discord.HTTPException:
                        failed += 1
                        continue
            await db.execute('DELETE FROM anti_raid_overwrites WHERE guild_id=? AND channel_id=?', guild.id, channel_id)
        if not failed:
            await self.set_config(guild.id, 'locked_until', 0)
        return failed

    @antiraid.command(name='unlock', extras={'perm': 'Administrator'})
    @commands.has_guild_permissions(administrator=True)
    async def antiraid_unlock(self, ctx):
        """Restore permissions saved by the anti-raid lockdown."""
        async with self.locks[ctx.guild.id]:
            failed = await self.restore_channels(ctx.guild)
        await ctx.send(view=error(f'Could not restore **{failed}** channels; the bot will retry.') if failed else success('AntiRaid lockdown lifted.'))

    @commands.Cog.listener()
    async def on_member_join(self, member):
        guild = member.guild
        async with self.locks[guild.id]:
            enabled, action, threshold, window, locked_until = await self.config(guild.id)
            if not enabled:
                return
            now = time.monotonic()
            joins = self.joins[guild.id]
            while joins and now - joins[0] >= window:
                joins.popleft()
            joins.append(now)
            while len(joins) > threshold:
                joins.popleft()
            if len(joins) < threshold:
                return
            if not locked_until:
                await self.set_config(guild.id, 'locked_until', int(time.time()) + 300)
                await self.lock_channels(guild)
                if guild.owner:
                    try:
                        await guild.owner.send(f'AntiRaid triggered: {len(joins)} joins in {window} seconds. Action: {action}.',
                                               allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        pass
            try:
                if action == 'ban':
                    await member.ban(reason='AntiRaid: rapid joins')
                elif action == 'kick':
                    await member.kick(reason='AntiRaid: rapid joins')
                else:
                    await member.timeout(datetime.timedelta(minutes=10), reason='AntiRaid: rapid joins')
            except discord.HTTPException:
                pass

    @tasks.loop(seconds=10)
    async def restore_loop(self):
        rows = await db.fetchall('SELECT guild_id FROM anti_raid WHERE locked_until>0 AND locked_until<=?', int(time.time()))
        for (guild_id,) in rows:
            guild = self.bot.get_guild(guild_id)
            if guild:
                async with self.locks[guild_id]:
                    await self.restore_channels(guild)

    @restore_loop.before_loop
    async def before_restore(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(AntiRaid(bot))
