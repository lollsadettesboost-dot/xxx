"""Count video attachments, links and embeds in readable channels."""
import re

import discord
from discord import ui
from discord.ext import commands

from utils.ui import box, error

VIDEO = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif)(?:[?#].*)?$', re.I)
LINK = re.compile(r'https?://[^\s<>"\')\]]+', re.I)


def video_keys(message):
    found = set()
    for attachment in message.attachments:
        if VIDEO.search(attachment.filename):
            found.add(('attachment', message.id, attachment.filename))
    for embed in message.embeds:
        url = embed.video.url if embed.video else None
        if url:
            found.add(('embed', url.split('?', 1)[0]))
    for match in LINK.findall(message.content or ''):
        url = match.rstrip(')>.,')
        if VIDEO.search(url):
            found.add(('link', url.split('?', 1)[0]))
    return found


def can_read(channel, member):
    permissions = channel.permissions_for(member)
    return permissions.view_channel and permissions.read_message_history


class VideoCount(commands.Cog):
    @commands.command(name='videocount')
    @commands.guild_only()
    async def videocount(self, ctx, channel: discord.TextChannel = None):
        """Count videos in an accessible channel or across accessible text channels."""
        channels = [channel] if channel else list(ctx.guild.text_channels)
        if channel and (not can_read(channel, ctx.author) or not can_read(channel, ctx.guild.me)):
            return await ctx.send(view=error('Both you and I need to be able to read that channel.'))
        channels = [ch for ch in channels if can_read(ch, ctx.author) and can_read(ch, ctx.guild.me)]
        if not channels:
            return await ctx.send(view=error('No readable text channels were found.'))
        message = await ctx.send(view=box(ui.TextDisplay('Counting videos…')))
        total = skipped = 0
        for ch in channels:
            found = set()
            try:
                async for item in ch.history(limit=None):
                    found.update(video_keys(item))
            except discord.HTTPException:
                skipped += 1
                continue
            total += len(found)
        text = f'### Video Count\nFound **{total}** videos in **{len(channels) - skipped}** readable channel(s).'
        if skipped:
            text += f'\nCould not finish **{skipped}** channel(s).'
        await message.edit(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(VideoCount())
