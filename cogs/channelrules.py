"""Optional channel and reaction moderation rules."""
import asyncio
import re

import discord
from discord.ext import commands

from utils import db
from utils.ui import error, success

IMAGE_URL = re.compile(r'https?://\S+\.(?:png|jpe?g|gif|webp)(?:\?\S*)?', re.I)


class ChannelRules(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.image_only = set()
        self.required_media = set()
        self.anti_self_react = set()
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS image_only_channels (channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS required_media_channels (channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS anti_self_react (guild_id INTEGER PRIMARY KEY);
        ''')
        await db.conn.commit()
        self.image_only = {(guild_id, channel_id) for channel_id, guild_id in await db.fetchall('SELECT channel_id, guild_id FROM image_only_channels')}
        self.required_media = {(guild_id, channel_id) for channel_id, guild_id in await db.fetchall('SELECT channel_id, guild_id FROM required_media_channels')}
        self.anti_self_react = {guild_id for (guild_id,) in await db.fetchall('SELECT guild_id FROM anti_self_react')}

    @commands.command(name='imageonly', extras={'perm': 'Manage Channels', 'usage': 'imageonly [channel]'})
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    async def imageonly(self, ctx, channel: discord.TextChannel = None):
        """Toggle image-only mode in a channel."""
        channel = channel or ctx.channel
        if not channel.permissions_for(ctx.guild.me).manage_messages:
            return await ctx.send(view=error('I need Manage Messages in that channel.'))
        key = (ctx.guild.id, channel.id)
        async with self.lock:
            enabled = key not in self.image_only
            if enabled:
                await db.execute('INSERT OR IGNORE INTO image_only_channels VALUES (?, ?)', channel.id, ctx.guild.id)
                self.image_only.add(key)
            else:
                await db.execute('DELETE FROM image_only_channels WHERE channel_id=? AND guild_id=?', channel.id, ctx.guild.id)
                self.image_only.discard(key)
        await ctx.send(view=success(f'Image-only mode **{"enabled" if enabled else "disabled"}** in {channel.mention}.'))

    @commands.command(name='antiselfreact', extras={'perm': 'Manage Server', 'usage': 'antiselfreact <on|off>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_messages=True)
    async def antiselfreact(self, ctx, state: str):
        """Toggle removal of reactions users add to their own messages."""
        state = state.lower()
        if state not in ('on', 'off'):
            return await ctx.send(view=error('Choose on or off.'))
        async with self.lock:
            if state == 'on':
                await db.execute('INSERT OR IGNORE INTO anti_self_react VALUES (?)', ctx.guild.id)
                self.anti_self_react.add(ctx.guild.id)
            else:
                await db.execute('DELETE FROM anti_self_react WHERE guild_id=?', ctx.guild.id)
                self.anti_self_react.discard(ctx.guild.id)
        await ctx.send(view=success(f'Anti self-react **{"enabled" if state == "on" else "disabled"}**.'))

    @commands.command(name='reqattach')
    @commands.guild_only()
    @commands.is_owner()
    async def reqattach(self, ctx, channel: discord.TextChannel):
        """Require an image or video attachment in a channel."""
        if not channel.permissions_for(ctx.guild.me).manage_messages:
            return await ctx.send(view=error('I need Manage Messages in that channel.'))
        async with self.lock:
            await db.execute('INSERT OR REPLACE INTO required_media_channels VALUES (?, ?)', channel.id, ctx.guild.id)
            self.required_media.add((ctx.guild.id, channel.id))
        await ctx.send(view=success(f'Image or video attachments required in {channel.mention}.'))

    @commands.command(name='unreqattach')
    @commands.guild_only()
    @commands.is_owner()
    async def unreqattach(self, ctx, channel: discord.TextChannel):
        """Remove a channel's attachment requirement."""
        async with self.lock:
            await db.execute('DELETE FROM required_media_channels WHERE channel_id=? AND guild_id=?', channel.id, ctx.guild.id)
            self.required_media.discard((ctx.guild.id, channel.id))
        await ctx.send(view=success(f'Attachment requirement removed in {channel.mention}.'))

    async def on_message(self, message):
        if not message.guild or message.author.bot:
            return
        key = (message.guild.id, message.channel.id)
        age = getattr(self.bot, 'get_cog', lambda name: None)('AgeModeration')
        monitored = age and key in age.channels
        requires_media = key in self.required_media
        image_only = key in self.image_only and not message.author.guild_permissions.manage_messages
        if not requires_media and not image_only and not monitored:
            return
        context = await self.bot.get_context(message)
        if context.prefix:
            return
        if requires_media and message.content and not any((a.content_type or '').startswith(('image/', 'video/')) for a in message.attachments):
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            return True
        if image_only and not message.attachments and not IMAGE_URL.search(message.content or ''):
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            return True
        if monitored:
            return await age.scan(message)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        if not payload.guild_id or payload.guild_id not in self.anti_self_react:
            return
        guild = self.bot.get_guild(payload.guild_id)
        channel = guild and guild.get_channel_or_thread(payload.channel_id)
        if not channel:
            return
        member = payload.member or guild.get_member(payload.user_id)
        if not member or member.bot:
            return
        try:
            message = await channel.fetch_message(payload.message_id)
            if message.author.id == payload.user_id:
                await message.remove_reaction(payload.emoji, member)
        except discord.HTTPException:
            pass


async def setup(bot):
    await bot.add_cog(ChannelRules(bot))
