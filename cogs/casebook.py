"""Persistent, server-scoped moderation cases."""
import asyncio
import time

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import box, error, success, warning_moderator


class CaseBook(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS moderation_cases (
            guild_id INTEGER NOT NULL, number INTEGER NOT NULL, kind TEXT NOT NULL, user_id INTEGER NOT NULL,
            moderator_id INTEGER NOT NULL, reason TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(guild_id, number))''')
        await db.conn.execute('CREATE TABLE IF NOT EXISTS moderation_case_counters (guild_id INTEGER PRIMARY KEY, next_number INTEGER NOT NULL)')
        await db.conn.commit()

    async def record(self, guild_id, kind, user_id, moderator_id, reason):
        async with self.lock:
            async with db.transaction() as connection:
                await connection.execute('INSERT INTO moderation_case_counters VALUES (?, 1) ON CONFLICT(guild_id) DO UPDATE SET next_number=next_number+1', (guild_id,))
                async with connection.execute('SELECT next_number FROM moderation_case_counters WHERE guild_id=?', (guild_id,)) as cursor:
                    number = (await cursor.fetchone())[0]
                await connection.execute('INSERT INTO moderation_cases VALUES (?, ?, ?, ?, ?, ?, ?)',
                                         (guild_id, number, kind, user_id, moderator_id, reason, int(time.time())))
        return number

    @commands.command(name='case')
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def case(self, ctx, number: int):
        """Show a moderation case in this server."""
        row = await db.fetchone('SELECT kind, user_id, moderator_id, reason, created FROM moderation_cases WHERE guild_id=? AND number=?', ctx.guild.id, number)
        if not row:
            return await ctx.send(view=error('Case not found.'))
        kind, user, moderator, reason, created = row
        text = f'### Case #{number}\n**Action:** {kind}\n**User:** <@{user}>\n**Moderator:** <@{moderator}>\n**Reason:** {reason[:1500]}\n**Date:** <t:{created}:R>'
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='cases')
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def cases(self, ctx, user: discord.User):
        """List this server's moderation cases for a user."""
        rows = await db.fetchall('SELECT number, kind, reason, created FROM moderation_cases WHERE guild_id=? AND user_id=? ORDER BY number DESC LIMIT 20', ctx.guild.id, user.id)
        lines = [f'**#{n}** {kind} — {reason[:120]} (<t:{created}:d>)' for n, kind, reason, created in rows]
        await ctx.send(view=box(ui.TextDisplay(f'### Cases for {discord.utils.escape_markdown(user.display_name)}\n' + ('\n'.join(lines) or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='history', aliases=['modhistory'])
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def history(self, ctx, user: discord.User = None):
        """Show recorded warnings and the current ban, when accessible."""
        user = user or ctx.author
        warnings = await db.fetchall('SELECT reason, mod_id, created FROM warnings WHERE guild_id=? AND user_id=? ORDER BY created DESC,id DESC LIMIT 15', ctx.guild.id, user.id)
        lines = [f'**Warning:** {reason[:120]} — {warning_moderator(moderator)} (<t:{created}:d>)' for reason, moderator, created in warnings]
        if ctx.guild.me.guild_permissions.ban_members:
            try:
                ban = await ctx.guild.fetch_ban(user)
                lines.append(f'**Currently banned:** {(ban.reason or "No reason")[:200]}')
            except discord.NotFound:
                pass
            except discord.Forbidden:
                lines.append('Could not check the current ban.')
        await ctx.send(view=box(ui.TextDisplay(f'### History for {discord.utils.escape_markdown(user.display_name)}\n' + ('\n'.join(lines) or 'No warnings recorded.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='mutehistory')
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def mutehistory(self, ctx, user: discord.User):
        """List this server's timeout cases for a user."""
        rows = await db.fetchall("SELECT number, reason, created FROM moderation_cases WHERE guild_id=? AND user_id=? AND kind='mute' ORDER BY number DESC LIMIT 20", ctx.guild.id, user.id)
        lines = [f'**#{number}** {reason[:120]} (<t:{created}:d>)' for number, reason, created in rows]
        await ctx.send(view=box(ui.TextDisplay('### Timeout History\n' + ('\n'.join(lines) or 'None.'))), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='editcase')
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def editcase(self, ctx, number: int, *, reason: str):
        """Update a case reason."""
        if not await db.fetchone('SELECT 1 FROM moderation_cases WHERE guild_id=? AND number=?', ctx.guild.id, number):
            return await ctx.send(view=error('Case not found.'))
        await db.execute('UPDATE moderation_cases SET reason=? WHERE guild_id=? AND number=?', reason[:1500], ctx.guild.id, number)
        await ctx.send(view=success(f'Case **#{number}** updated.'))

    @commands.command(name='deletecase')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def deletecase(self, ctx, number: int):
        """Delete a case from this server."""
        if not await db.fetchone('SELECT 1 FROM moderation_cases WHERE guild_id=? AND number=?', ctx.guild.id, number):
            return await ctx.send(view=error('Case not found.'))
        await db.execute('DELETE FROM moderation_cases WHERE guild_id=? AND number=?', ctx.guild.id, number)
        await ctx.send(view=success(f'Case **#{number}** deleted.'))


async def setup(bot):
    await bot.add_cog(CaseBook(bot))
