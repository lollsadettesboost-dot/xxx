"""Source staff labels and user protection using the existing AntiNuke policy."""
import asyncio
import weakref

import discord
from discord.ext import commands

from utils import db
from utils.checks import owner_or_extraowner
from utils.ui import error, success

ROLE_NOTE = 'This label is informational. Roles are not exempt from AntiNuke.'


class SecurityBindings(commands.Cog):
    def __init__(self):
        self.locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS security_role_labels (guild_id INTEGER, role_id INTEGER, PRIMARY KEY(guild_id,role_id))')
        await db.conn.commit()

    def lock_for(self, guild_id):
        return self.locks.setdefault(guild_id, asyncio.Lock())

    async def add_staff(self, ctx, role):
        if role.is_default():
            return await ctx.send(view=error('Choose a role other than @everyone.'))
        async with self.lock_for(ctx.guild.id):
            await db.execute('INSERT OR IGNORE INTO security_role_labels VALUES (?,?)', ctx.guild.id, role.id)
        await ctx.send(view=success(f'Staff label saved. {ROLE_NOTE}'))

    @commands.group(name='bind', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @owner_or_extraowner()
    async def bind(self, ctx):
        """Manage informational staff role labels."""
        await ctx.send(view=error('Use `bind staff <role>`. ' + ROLE_NOTE))

    @bind.command(name='staff')
    @commands.guild_only()
    @owner_or_extraowner()
    async def bind_staff(self, ctx, role: discord.Role):
        await self.add_staff(ctx, role)

    @commands.command(name='staffrole')
    @commands.guild_only()
    @owner_or_extraowner()
    async def staffrole(self, ctx, role: discord.Role):
        """Save a staff role label without changing AntiNuke exemptions."""
        await self.add_staff(ctx, role)

    @commands.command(name='protect')
    @commands.guild_only()
    @owner_or_extraowner()
    async def protect(self, ctx, target: discord.Member | discord.Role):
        """Toggle a user whitelist entry or an informational role label."""
        async with self.lock_for(ctx.guild.id):
            if isinstance(target, discord.Role):
                if target.is_default():
                    return await ctx.send(view=error('Choose a role other than @everyone.'))
                row = await db.fetchone('SELECT 1 FROM security_role_labels WHERE guild_id=? AND role_id=?', ctx.guild.id, target.id)
                if row:
                    await db.execute('DELETE FROM security_role_labels WHERE guild_id=? AND role_id=?', ctx.guild.id, target.id)
                else:
                    await db.execute('INSERT INTO security_role_labels VALUES (?,?)', ctx.guild.id, target.id)
                message = ('Role label removed. ' if row else 'Role label saved. ') + ROLE_NOTE
            else:
                if not await db.fetchone('SELECT 1 FROM antinuke WHERE guild_id=?', ctx.guild.id):
                    return await ctx.send(view=error('Antinuke is not configured. Run `antinuke enable` first.'))
                row = await db.fetchone('SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?', ctx.guild.id, target.id)
                if row:
                    await db.execute('DELETE FROM whitelist WHERE guild_id=? AND user_id=?', ctx.guild.id, target.id)
                else:
                    await db.execute('INSERT INTO whitelist VALUES (?,?)', ctx.guild.id, target.id)
                message = 'User removed from the AntiNuke whitelist.' if row else 'User added to the AntiNuke whitelist.'
        await ctx.send(view=success(message))


async def setup(bot):
    await bot.add_cog(SecurityBindings())
