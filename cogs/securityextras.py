"""Optional honeypot and security incident tools."""
import time
import logging

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import box, error, success


class SecurityExtras(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.honeypots = set()

    async def cog_load(self):
        await db.conn.executescript('''
          CREATE TABLE IF NOT EXISTS honeypot_channels (guild_id INTEGER, channel_id INTEGER PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS security_incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, kind TEXT, detail TEXT, created INTEGER);
        ''')
        await db.conn.commit()
        self.honeypots = set(await db.fetchall('SELECT guild_id,channel_id FROM honeypot_channels'))

    async def incident(self, guild_id, kind, detail):
        await db.execute('INSERT INTO security_incidents (guild_id,kind,detail,created) VALUES (?,?,?,?)', guild_id, kind, detail[:300], int(time.time()))

    async def scan(self, message):
        if (message.guild.id, message.channel.id) not in self.honeypots or message.author.guild_permissions.administrator:
            return False
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        try:
            await message.author.ban(delete_message_seconds=0, reason='Honeypot channel interaction')
        except discord.HTTPException:
            return True
        try:
            await self.incident(message.guild.id, 'Honeypot', f'Banned user {message.author.id}')
            book = self.bot.get_cog('CaseBook')
            if book:
                await book.record(message.guild.id, 'ban', message.author.id, self.bot.user.id, 'Honeypot channel interaction')
        except Exception:
            logging.exception('Could not save honeypot incident')
        return True

    @commands.group(name='honeypot', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def honeypot(self, ctx):
        """Manage a channel that bans non-administrators who post in it."""
        await ctx.send(view=error('Use `honeypot setup` or `honeypot remove`.'))

    @honeypot.command(name='setup')
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_channels=True, ban_members=True, manage_messages=True)
    async def honeypot_setup(self, ctx):
        overwrites = {ctx.guild.default_role: discord.PermissionOverwrite(view_channel=True)}
        channel = await ctx.guild.create_text_channel('free-nitro', overwrites=overwrites, reason='Honeypot setup')
        try:
            await db.execute('INSERT INTO honeypot_channels VALUES (?, ?)', ctx.guild.id, channel.id)
        except Exception:
            try:
                await channel.delete(reason='Honeypot setup failed')
            except discord.HTTPException:
                pass
            raise
        self.honeypots.add((ctx.guild.id, channel.id))
        await ctx.send(view=success(f'Honeypot created: {channel.mention}. Non-administrators who post there are banned.'))

    @honeypot.command(name='remove', aliases=['off'])
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def honeypot_remove(self, ctx):
        removed = failed = 0
        for guild_id, channel_id in list(self.honeypots):
            if guild_id != ctx.guild.id:
                continue
            channel = ctx.guild.get_channel(channel_id)
            if channel:
                try:
                    await channel.delete(reason='Honeypot removed')
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    failed += 1
                    continue
            await db.execute('DELETE FROM honeypot_channels WHERE channel_id=? AND guild_id=?', channel_id, guild_id)
            self.honeypots.discard((guild_id, channel_id))
            removed += 1
        await ctx.send(view=success(f'Removed **{removed}** honeypots · **{failed}** failed.'))

    @commands.command(name='panic')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def panic(self, ctx):
        """Lock all text channels and record a security incident."""
        changed = failed = 0
        for channel in ctx.guild.text_channels:
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            overwrite.send_messages = False
            try:
                await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite, reason=f'Panic triggered by {ctx.author}')
                changed += 1
            except discord.HTTPException:
                failed += 1
        await self.incident(ctx.guild.id, 'Panic', f'Triggered by user {ctx.author.id}')
        await ctx.send(view=success(f'Locked **{changed}** channels · **{failed}** failed. Use `unlockdown` to clear the restrictions.'))

    @commands.command(name='incidents')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def incidents(self, ctx):
        """Show recent recorded security incidents."""
        rows = await db.fetchall('SELECT kind,detail,created FROM security_incidents WHERE guild_id=? ORDER BY id DESC LIMIT 15', ctx.guild.id)
        lines = [f'**{kind}** — {discord.utils.escape_markdown(detail)} — <t:{created}:R>' for kind, detail, created in rows]
        await ctx.send(view=box(ui.TextDisplay('### Security Incidents\n' + ('\n'.join(lines) or 'None.'))), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SecurityExtras(bot))
