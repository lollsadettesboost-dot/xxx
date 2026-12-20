"""Server-local user reports and recent audit entries."""
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success


class ModReports(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS mod_report_channels (guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL)')
        await db.conn.commit()

    @commands.command(name='modlog')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def modlog(self, ctx, destination: str):
        """Configure or disable the destination for user reports."""
        if destination.lower() == 'off':
            await db.execute('DELETE FROM mod_report_channels WHERE guild_id=?', ctx.guild.id)
            return await ctx.send(view=success('User report destination cleared.'))
        try:
            channel = await commands.TextChannelConverter().convert(ctx, destination)
        except commands.BadArgument:
            return await ctx.send(view=error('Choose a text channel or use `modlog off`.'))
        perms = channel.permissions_for(ctx.guild.me)
        if not perms.view_channel or not perms.send_messages:
            return await ctx.send(view=error('I need permission to view and send messages in that channel.'))
        await db.execute('INSERT OR REPLACE INTO mod_report_channels VALUES (?, ?)', ctx.guild.id, channel.id)
        await ctx.send(view=success(f'User reports will be sent to {channel.mention}.'), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='modreport')
    @commands.guild_only()
    async def modreport(self, ctx, user: discord.User, *, reason: str):
        """Report a user to this server's moderators."""
        row = await db.fetchone('SELECT channel_id FROM mod_report_channels WHERE guild_id=?', ctx.guild.id)
        channel = ctx.guild.get_channel(row[0]) if row else None
        if not channel:
            return await ctx.send(view=error('No user report destination is configured.'))
        text = (f'### User Report\n**Reported:** {discord.utils.escape_markdown(str(user))} (`{user.id}`)\n'
                f'**Reported by:** {discord.utils.escape_markdown(str(ctx.author))} (`{ctx.author.id}`)\n'
                f'**Channel:** {ctx.channel.mention}\n**Reason:** {discord.utils.escape_markdown(reason[:2000])}')
        try:
            await channel.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('Could not submit the report.'))
        await ctx.send(view=success(f'Report submitted for **{discord.utils.escape_markdown(str(user))}**.'), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='modlogs')
    @commands.guild_only()
    @commands.has_guild_permissions(view_audit_log=True)
    @commands.bot_has_guild_permissions(view_audit_log=True)
    async def modlogs(self, ctx, user: discord.User = None):
        """Show recent audit entries, optionally filtered by user."""
        lines = []
        async for entry in ctx.guild.audit_logs(limit=10):
            if user and getattr(entry.target, 'id', None) != user.id and getattr(entry.user, 'id', None) != user.id:
                continue
            action = discord.utils.escape_markdown(entry.action.name.replace('_', ' ').title())
            actor = discord.utils.escape_markdown(str(entry.user or 'Unknown'))
            target = discord.utils.escape_markdown(str(entry.target or 'Unknown'))
            reason = discord.utils.escape_markdown(str(entry.reason or 'No reason'))
            lines.append(f'**{action}** — {actor[:100]} → {target[:100]}\n{reason[:200]}')
        await ctx.send(view=box(ui.TextDisplay('### Mod Logs\n' + ('\n'.join(lines)[:3500] or 'No recent actions found.'))),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(ModReports(bot))
