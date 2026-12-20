"""Optional, administrator-configured join mentions."""
import asyncio

import aiosqlite
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.banners import banner
from utils.components import Owned, button, header, panel, row
from utils.ui import error, sep, success


class PingOnJoinPanel(Owned):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        self.guild_id = ctx.guild.id

    async def allowed(self, interaction):
        perms = interaction.user.guild_permissions
        if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                not (perms.manage_guild or perms.administrator)):
            await interaction.response.send_message('Manage Server permission is required.', ephemeral=True)
            return False
        return True

    async def view(self):
        enabled, channels = await self.cog.settings(self.guild_id)
        text = (f'### Ping on Join\n**Status:** {"On" if enabled else "Off"}\n'
                f'**Channels:** {", ".join(f"<#{ident}>" for ident in channels) or "None"}\n'
                '-# Mentions are deleted immediately after they are sent.')
        async def toggle(i):
            if not await self.allowed(i):
                return
            if not enabled and not channels:
                return await i.response.send_message('Choose at least one channel first.', ephemeral=True)
            if not await self.cog.set_enabled(self.guild_id, not enabled):
                return await i.response.send_message('Choose at least one channel first.', ephemeral=True)
            await i.response.edit_message(view=await self.view())
        async def choose(i):
            if not await self.allowed(i):
                return
            selection = ui.ChannelSelect(placeholder='Choose all channels to use...', min_values=0, max_values=25,
                                         channel_types=[discord.ChannelType.text, discord.ChannelType.news])
            async def selected(si):
                if not await self.allowed(si):
                    return
                channels = [self.ctx.guild.get_channel(item.id) for item in selection.values]
                if any(not channel or not self.cog.can_send(channel, self.ctx.guild.me) for channel in channels):
                    return await si.response.send_message('I need to view and send messages in every chosen channel.', ephemeral=True)
                await self.cog.set_channels(self.guild_id, [channel.id for channel in channels])
                await si.response.edit_message(view=await self.view())
            selection.callback = selected
            async def back(si):
                if await self.allowed(si):
                    await si.response.edit_message(view=await self.view())
            await i.response.edit_message(view=panel(header(self.ctx.guild, '> Choose channels for join mentions.'),
                sep(), ui.TextDisplay('The selected channels replace the current list.'), row(selection), row(button('Back', back))))
        return panel(banner('liability'), header(self.ctx.guild, '> Configure join mentions.'), sep(), ui.TextDisplay(text), sep(),
                     row(button('Disable' if enabled else 'Enable', toggle), button('Channels', choose)))


class PingOnJoin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS ping_on_join (guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS ping_on_join_channels (guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id));
        ''')
        await db.conn.commit()

    async def settings(self, guild_id):
        config = await db.fetchone('SELECT enabled FROM ping_on_join WHERE guild_id=?', guild_id)
        rows = await db.fetchall('SELECT channel_id FROM ping_on_join_channels WHERE guild_id=? ORDER BY channel_id', guild_id)
        return bool(config and config[0]), [row[0] for row in rows]

    @staticmethod
    def can_send(channel, me):
        if not me:
            return False
        perms = channel.permissions_for(me)
        return perms.view_channel and perms.send_messages

    async def set_enabled(self, guild_id, enabled):
        async with aiosqlite.connect(db.DB_PATH) as connection:
            await db.configure_connection(connection)
            await connection.execute('BEGIN IMMEDIATE')
            async with connection.execute('SELECT 1 FROM ping_on_join_channels WHERE guild_id=? LIMIT 1', (guild_id,)) as cursor:
                has_channels = await cursor.fetchone()
            if enabled and not has_channels:
                await connection.rollback()
                return False
            await connection.execute('INSERT INTO ping_on_join (guild_id,enabled) VALUES (?,?) '
                                     'ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled', (guild_id, int(enabled)))
            await connection.commit()
            return True

    async def set_channels(self, guild_id, channels):
        async with aiosqlite.connect(db.DB_PATH) as connection:
            await db.configure_connection(connection)
            await connection.execute('BEGIN IMMEDIATE')
            try:
                await connection.execute('DELETE FROM ping_on_join_channels WHERE guild_id=?', (guild_id,))
                await connection.executemany('INSERT INTO ping_on_join_channels VALUES (?,?)', [(guild_id, ident) for ident in set(channels)])
                if not channels:
                    await connection.execute('INSERT INTO ping_on_join VALUES (?,0) ON CONFLICT(guild_id) DO UPDATE SET enabled=0', (guild_id,))
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def change_channel(self, guild_id, channel_id, add):
        async with aiosqlite.connect(db.DB_PATH) as connection:
            await db.configure_connection(connection)
            await connection.execute('BEGIN IMMEDIATE')
            try:
                if add:
                    async with connection.execute('SELECT COUNT(*) FROM ping_on_join_channels WHERE guild_id=?', (guild_id,)) as cursor:
                        count = (await cursor.fetchone())[0]
                    async with connection.execute('SELECT 1 FROM ping_on_join_channels WHERE guild_id=? AND channel_id=?', (guild_id, channel_id)) as cursor:
                        exists = await cursor.fetchone()
                    if count >= 25 and not exists:
                        await connection.rollback()
                        return False
                    await connection.execute('INSERT OR IGNORE INTO ping_on_join_channels VALUES (?,?)', (guild_id, channel_id))
                else:
                    await connection.execute('DELETE FROM ping_on_join_channels WHERE guild_id=? AND channel_id=?', (guild_id, channel_id))
                    await connection.execute('UPDATE ping_on_join SET enabled=0 WHERE guild_id=? AND NOT EXISTS '
                                             '(SELECT 1 FROM ping_on_join_channels WHERE guild_id=?)', (guild_id, guild_id))
                await connection.commit()
                return True
            except BaseException:
                await connection.rollback()
                raise

    @commands.group(name='pingonjoin', aliases=['poj'], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def pingonjoin(self, ctx):
        """Configure temporary mentions for newly joined members."""
        await ctx.send(view=await PingOnJoinPanel(ctx, self).view(), allowed_mentions=discord.AllowedMentions.none())

    @pingonjoin.command(name='on', aliases=['enable'])
    @commands.has_guild_permissions(manage_guild=True)
    async def enable(self, ctx):
        if not await self.set_enabled(ctx.guild.id, True):
            return await ctx.send(view=error('Choose at least one channel first.'))
        await ctx.send(view=success('Ping on join enabled.'))

    @pingonjoin.command(name='off', aliases=['disable'])
    @commands.has_guild_permissions(manage_guild=True)
    async def disable(self, ctx):
        await self.set_enabled(ctx.guild.id, False)
        await ctx.send(view=success('Ping on join disabled.'))

    @pingonjoin.command(name='add')
    @commands.has_guild_permissions(manage_guild=True)
    async def add(self, ctx, channel: discord.TextChannel):
        if not self.can_send(channel, ctx.guild.me):
            return await ctx.send(view=error('I cannot send messages in that channel.'))
        if not await self.change_channel(ctx.guild.id, channel.id, True):
            return await ctx.send(view=error('Choose at most 25 channels.'))
        await ctx.send(view=success('Join mention channel added.'))

    @pingonjoin.command(name='remove')
    @commands.has_guild_permissions(manage_guild=True)
    async def remove(self, ctx, channel: discord.TextChannel):
        await self.change_channel(ctx.guild.id, channel.id, False)
        await ctx.send(view=success('Join mention channel removed.'))

    @commands.Cog.listener()
    async def on_member_join(self, member):
        enabled, channels = await self.settings(member.guild.id)
        if not enabled:
            return
        for ident in channels:
            channel = member.guild.get_channel(ident)
            if not channel or not self.can_send(channel, member.guild.me):
                continue
            try:
                message = await channel.send(member.mention,
                    allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False))
                await message.delete()
            except (discord.HTTPException, asyncio.TimeoutError):
                continue


async def setup(bot):
    await bot.add_cog(PingOnJoin(bot))
