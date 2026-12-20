"""Post popular messages to a configured starboard channel."""
import asyncio

import discord
from discord import ui
from discord.ext import commands

from cogs.reactionroles import emoji_key
from utils import db, emojis as E
from utils.ui import box, error, success


class Starboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._locks = {}

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS starboard_config (
                guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, threshold INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS starboard_posts (
                guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, message_id));
        ''')
        await db.conn.commit()

    @commands.group(name='starboard', invoke_without_command=True,
                    extras={'perm': 'Manage Server', 'usage': 'starboard <channel> [threshold]'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def starboard(self, ctx, channel: discord.TextChannel, threshold: int = 3):
        """Configure a channel for messages that receive enough stars."""
        if not 1 <= threshold <= 100:
            return await ctx.send(view=error('The threshold must be between 1 and 100.'))
        perms = channel.permissions_for(ctx.guild.me)
        if not (perms.view_channel and perms.send_messages):
            return await ctx.send(view=error('I cannot send messages in that channel.'))
        await db.execute('INSERT OR REPLACE INTO starboard_config VALUES (?, ?, ?)', ctx.guild.id, channel.id, threshold)
        await ctx.send(view=success(f'Starboard set to {channel.mention} with threshold **{threshold}**.'))

    @starboard.command(name='off', extras={'perm': 'Manage Server'})
    @commands.has_guild_permissions(manage_guild=True)
    async def starboard_off(self, ctx):
        """Disable the server starboard."""
        await db.execute('DELETE FROM starboard_config WHERE guild_id=?', ctx.guild.id)
        await ctx.send(view=success('Starboard disabled.'))

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        if not payload.guild_id or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        if getattr(payload, 'member', None) and payload.member.bot:
            return
        current = discord.PartialEmoji.from_str(E.STAR)
        if emoji_key(payload.emoji) not in {emoji_key(current), '1356027539906105417'}:
            return
        config = await db.fetchone('SELECT channel_id, threshold FROM starboard_config WHERE guild_id=?', payload.guild_id)
        if not config:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        source = guild.get_channel_or_thread(payload.channel_id)
        target = guild.get_channel(config[0])
        if not source or not target or source.id == target.id or isinstance(source, discord.Thread):
            return
        # Do not copy content from channels that can exclude any server member.
        if not source.permissions_for(guild.default_role).view_channel:
            return
        if any(overwrite.view_channel is False for overwrite in source.overwrites.values()):
            return
        key = (payload.guild_id, payload.message_id)
        lock = self._locks.setdefault(payload.guild_id, asyncio.Lock())
        async with lock:
            if await db.fetchone('SELECT 1 FROM starboard_posts WHERE guild_id=? AND message_id=?', *key):
                return
            try:
                message = await source.fetch_message(payload.message_id)
                reaction = next((r for r in message.reactions if emoji_key(r.emoji if isinstance(r.emoji, discord.PartialEmoji) else discord.PartialEmoji.from_str(str(r.emoji))) == emoji_key(payload.emoji)), None)
                if not reaction or reaction.count < config[1]:
                    return
                content = message.content[:3000] or '*No text*'
                text = f'### {E.STAR} {reaction.count} · #{source.name}\n**{discord.utils.escape_markdown(message.author.display_name)}**\n{content}\n[Jump to message]({message.jump_url})'
                children = [ui.TextDisplay(text)]
                if message.attachments and message.attachments[0].content_type and message.attachments[0].content_type.startswith('image/'):
                    children.append(ui.MediaGallery(discord.MediaGalleryItem(message.attachments[0].url)))
                await target.send(view=box(*children), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                return
            await db.execute('INSERT OR IGNORE INTO starboard_posts VALUES (?, ?)', *key)


async def setup(bot):
    await bot.add_cog(Starboard(bot))
