"""Lock member nicknames using the server's normal moderation hierarchy."""
import asyncio
import logging
import weakref

import discord
from discord.ext import commands

from cogs.rolecontrols import can_manage_member
from utils import db
from utils.ui import error, success


class NickLock(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS nickname_locks (guild_id INTEGER, user_id INTEGER, nickname TEXT NOT NULL, PRIMARY KEY(guild_id, user_id))')
        await db.conn.commit()

    def lock_for(self, guild_id, user_id):
        return self.locks.setdefault((guild_id, user_id), asyncio.Lock())

    @commands.command(name='fn')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_nicknames=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def force_nickname(self, ctx, member: discord.Member, *, nickname: str = ''):
        """Lock a member's nickname, or unlock it when omitted."""
        if not can_manage_member(ctx, member):
            return await ctx.send(view=error('That member is above your or my highest role.'))
        nickname = nickname.strip()
        if len(nickname) > 32:
            return await ctx.send(view=error('Nicknames must be 1–32 characters.'))
        async with self.lock_for(ctx.guild.id, member.id):
            if nickname:
                await member.edit(nick=nickname, reason=f'Nickname locked by {ctx.author}')
                await db.execute('INSERT OR REPLACE INTO nickname_locks VALUES (?, ?, ?)', ctx.guild.id, member.id, nickname)
                result = f'Nickname locked for **{discord.utils.escape_markdown(member.display_name)}**.'
            else:
                await db.execute('DELETE FROM nickname_locks WHERE guild_id=? AND user_id=?', ctx.guild.id, member.id)
                result = f'Nickname unlocked for **{discord.utils.escape_markdown(member.display_name)}**.'
        await ctx.send(view=success(result), allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.nick == after.nick:
            return
        async with self.lock_for(after.guild.id, after.id):
            row = await db.fetchone('SELECT nickname FROM nickname_locks WHERE guild_id=? AND user_id=?', after.guild.id, after.id)
            if not row or after.nick == row[0]:
                return
            if after.id == after.guild.owner_id or not after.guild.me.guild_permissions.manage_nicknames or after.top_role >= after.guild.me.top_role:
                return
            try:
                await after.edit(nick=row[0], reason='Enforcing locked nickname')
            except discord.HTTPException:
                logging.exception('Could not enforce a locked nickname in guild %s', after.guild.id)


async def setup(bot):
    await bot.add_cog(NickLock(bot))
