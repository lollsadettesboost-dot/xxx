"""Opt-in introduction age screening and moderator review."""
import asyncio
import logging

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.agecheck import check_age
from utils.ui import ACCENT, box, error, success


class AgeReview(ui.LayoutView):
    def __init__(self, cog, guild_id, user_id, report=None):
        super().__init__(timeout=None)
        self.cog, self.guild_id, self.user_id = cog, guild_id, user_id
        self.report = report
        self.guard = asyncio.Lock()
        self.handled = False
        ban = ui.Button(label='Ban', style=discord.ButtonStyle.danger, custom_id=f'age:ban:{guild_id}:{user_id}')
        ignore = ui.Button(label='Ignore', style=discord.ButtonStyle.secondary, custom_id=f'age:ignore:{guild_id}:{user_id}')
        ban.callback = self.ban
        ignore.callback = self.ignore
        row = ui.ActionRow()
        row.add_item(ban)
        row.add_item(ignore)
        children = ([ui.TextDisplay(report)] if report else []) + [ui.TextDisplay('Review this report using the buttons below.'), row]
        self.add_item(ui.Container(*children, accent_colour=ACCENT))

    async def verify(self, interaction):
        if not interaction.guild or interaction.guild.id != self.guild_id or not interaction.user.guild_permissions.ban_members:
            await interaction.response.send_message('You need Ban Members in this server.', ephemeral=True)
            return False
        if self.handled:
            await interaction.response.send_message('This report has already been handled.', ephemeral=True)
            return False
        return True

    async def finish(self, interaction, status):
        self.handled = True
        await db.execute('DELETE FROM age_review_messages WHERE message_id=?', interaction.message.id)
        report = self.report
        if not report:
            for container in interaction.message.components:
                report = next((getattr(child, 'content', None) for child in getattr(container, 'children', [])
                               if (getattr(child, 'content', None) or '').startswith('### Age report')), None)
                if report:
                    break
        self.clear_items()
        children = ([ui.TextDisplay(report)] if report else []) + [ui.TextDisplay(f'Reviewed: **{status}**.')]
        self.add_item(ui.Container(*children, accent_colour=ACCENT))
        await interaction.message.edit(view=self, allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    async def ban(self, interaction):
        async with self.guard:
            if not await self.verify(interaction):
                return
            guild = interaction.guild
            member = guild.get_member(self.user_id)
            if self.user_id in (guild.owner_id, guild.me.id) or (member and
                (member.top_role >= guild.me.top_role or (interaction.user.id != guild.owner_id and member.top_role >= interaction.user.top_role))):
                return await interaction.response.send_message('That member is above your or my highest role.', ephemeral=True)
            await interaction.response.defer()
            try:
                await guild.ban(discord.Object(id=self.user_id), reason=f'Age report reviewed by {interaction.user}', delete_message_seconds=604800)
            except discord.HTTPException:
                return await interaction.followup.send('I could not ban that member.', ephemeral=True)
            book = self.cog.bot.get_cog('CaseBook')
            if book:
                try:
                    await book.record(guild.id, 'ban', self.user_id, interaction.user.id, 'Age report')
                except Exception:
                    logging.exception('Could not save age review case')
            await self.finish(interaction, 'banned')

    async def ignore(self, interaction):
        async with self.guard:
            if not await self.verify(interaction):
                return
            await interaction.response.defer()
            await self.finish(interaction, 'ignored')


class AgeModeration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.channels = set()
        self.configs = {}
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS age_channels (guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, PRIMARY KEY(guild_id, channel_id));
            CREATE TABLE IF NOT EXISTS age_config (guild_id INTEGER PRIMARY KEY, log_channel_id INTEGER, role_id INTEGER);
            CREATE TABLE IF NOT EXISTS age_review_messages (message_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL);
        ''')
        await db.conn.commit()
        self.channels = set(await db.fetchall('SELECT guild_id, channel_id FROM age_channels'))
        self.configs = {g: (channel, role) for g, channel, role in await db.fetchall('SELECT guild_id, log_channel_id, role_id FROM age_config')}
        for message_id, guild_id, user_id in await db.fetchall('SELECT message_id, guild_id, user_id FROM age_review_messages'):
            self.bot.add_view(AgeReview(self, guild_id, user_id), message_id=message_id)

    async def scan(self, message):
        result = check_age(message.content)
        if not result:
            return
        try:
            await message.delete()
        except discord.HTTPException:
            return
        kind, reason = result
        if kind == 'no_age':
            return True
        log_id, role_id = self.configs.get(message.guild.id, (None, None))
        channel = message.guild.get_channel(log_id) if log_id else None
        if not channel:
            return True
        role = message.guild.get_role(role_id) if role_id else None
        content = discord.utils.escape_markdown(message.content[:800])
        header = f'### Age report\n**User:** <@{message.author.id}>\n**Channel:** <#{message.channel.id}>\n**Reason:** {reason}\n**Message:**\n{content}'
        view = AgeReview(self, message.guild.id, message.author.id, report=header)
        try:
            report = await channel.send(content=role.mention if role else None, view=view,
                                        allowed_mentions=discord.AllowedMentions(roles=[role] if role else [], users=False, everyone=False))
        except discord.HTTPException:
            return True
        await db.execute('INSERT OR REPLACE INTO age_review_messages VALUES (?, ?, ?)', report.id, message.guild.id, message.author.id)
        return True

    @commands.command(name='addc')
    @commands.guild_only()
    @commands.is_owner()
    async def addc(self, ctx, channel: discord.TextChannel):
        """Enable age screening in a channel."""
        if not channel.permissions_for(ctx.guild.me).manage_messages:
            return await ctx.send(view=error('I need Manage Messages in that channel.'))
        async with self.lock:
            await db.execute('INSERT OR IGNORE INTO age_channels VALUES (?, ?)', ctx.guild.id, channel.id)
            self.channels.add((ctx.guild.id, channel.id))
        await ctx.send(view=success(f'Age screening enabled in {channel.mention}.'))

    @commands.command(name='delc')
    @commands.guild_only()
    @commands.is_owner()
    async def delc(self, ctx, channel: discord.TextChannel):
        """Stop screening a channel."""
        async with self.lock:
            await db.execute('DELETE FROM age_channels WHERE guild_id=? AND channel_id=?', ctx.guild.id, channel.id)
            self.channels.discard((ctx.guild.id, channel.id))
        await ctx.send(view=success(f'Age screening disabled in {channel.mention}.'))

    async def save_config(self, guild_id, log_id, role_id):
        await db.execute('INSERT OR REPLACE INTO age_config VALUES (?, ?, ?)', guild_id, log_id, role_id)
        self.configs[guild_id] = (log_id, role_id)

    @commands.command(name='amlog')
    @commands.guild_only()
    @commands.is_owner()
    async def amlog(self, ctx, channel: discord.TextChannel):
        """Set the age-screening review channel."""
        async with self.lock:
            await self.save_config(ctx.guild.id, channel.id, self.configs.get(ctx.guild.id, (None, None))[1])
        await ctx.send(view=success(f'Age reports will be sent to {channel.mention}.'))

    @commands.command(name='modr')
    @commands.guild_only()
    @commands.is_owner()
    async def modr(self, ctx, role: discord.Role):
        """Set the role mentioned in age reports."""
        async with self.lock:
            await self.save_config(ctx.guild.id, self.configs.get(ctx.guild.id, (None, None))[0], role.id)
        await ctx.send(view=success('Age report role updated.'))

    @commands.command(name='amlist')
    @commands.guild_only()
    @commands.is_owner()
    async def amlist(self, ctx):
        """Show age-screening channels and report settings."""
        channels = ', '.join(f'<#{channel}>' for guild, channel in sorted(self.channels) if guild == ctx.guild.id) or 'None'
        log_id, role_id = self.configs.get(ctx.guild.id, (None, None))
        text = f'### Age Screening\n**Channels:** {channels}\n**Log:** {f"<#{log_id}>" if log_id else "None"}\n**Role:** {f"<@&{role_id}>" if role_id else "None"}'
        await ctx.send(view=box(ui.TextDisplay(text[:3800])), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(AgeModeration(bot))
