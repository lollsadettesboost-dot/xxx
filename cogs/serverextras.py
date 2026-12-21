"""Additional server information commands."""
import platform

import discord
import psutil
from discord import ui
from discord.ext import commands

from utils import db
from utils import emojis as E
from utils.pagination import ResultsView
from utils.ui import box, error


async def send_role_list(ctx):
    roles = sorted((r for r in ctx.guild.roles if not r.is_default()), key=lambda r: r.position, reverse=True)
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(ctx.guild.name))
    entries = [f'`{index:02}` {role.mention}{E.UI_SEPARATOR}`{role.id}`'
               for index, role in enumerate(roles, 1)]
    await ctx.send(view=ResultsView(ctx, f'Roles in {name}', f'{len(roles)} roles', entries),
                   allowed_mentions=discord.AllowedMentions.none())


class ServerExtras(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def display(self, ctx, title, content):
        await ctx.send(view=box(ui.TextDisplay(f'### {title}\n{str(content)[:3400] or "None."}')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='emojilist')
    async def emojilist(self, ctx):
        """List the server's custom emojis."""
        guild = ctx.guild
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(guild.name))
        entries = [f'`{index:02}` {emoji} **{discord.utils.escape_markdown(emoji.name)}**'
                   f'{E.UI_SEPARATOR}[`{emoji.id}`]({emoji.url})'
                   for index, emoji in enumerate(guild.emojis, 1)]
        count = (f'{len(entries)} of {guild.emoji_limit} emojis' if len(entries) <= guild.emoji_limit else
                 f'{len(entries)} emojis · {guild.emoji_limit} slots per type')
        await ctx.send(view=ResultsView(ctx, f'Emojis in {name}', count, entries,
                                       single_page_controls=False),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='stickerlist')
    async def stickerlist(self, ctx):
        """List the server's stickers."""
        await self.display(ctx, 'Server Stickers', '\n'.join(s.name for s in ctx.guild.stickers) or 'No stickers.')

    @commands.command(name='emojicount')
    async def emojicount(self, ctx):
        """Count the server's custom emojis."""
        await self.display(ctx, 'Emoji Count', str(len(ctx.guild.emojis)))

    @commands.command(name='stickercount')
    async def stickercount(self, ctx):
        """Count the server's stickers."""
        await self.display(ctx, 'Sticker Count', str(len(ctx.guild.stickers)))

    @commands.command(name='rolelist')
    async def rolelist(self, ctx):
        """List roles by position."""
        await send_role_list(ctx)

    @commands.command(name='textchannels')
    async def textchannels(self, ctx):
        """List text channels visible to you."""
        channels = [c for c in ctx.guild.text_channels if c.permissions_for(ctx.author).view_channel]
        await self.display(ctx, 'Text Channels', '\n'.join(c.mention for c in channels[:40]) or 'No visible text channels.')

    @commands.command(name='voicechannels')
    async def voicechannels(self, ctx):
        """List voice channels visible to you."""
        channels = [c for c in ctx.guild.voice_channels if c.permissions_for(ctx.author).view_channel]
        await self.display(ctx, 'Voice Channels', '\n'.join(c.mention for c in channels[:40]) or 'No visible voice channels.')

    @commands.command(name='categorylist')
    async def categorylist(self, ctx):
        """List categories visible to you."""
        categories = [c for c in ctx.guild.categories if c.permissions_for(ctx.author).view_channel]
        await self.display(ctx, 'Categories', '\n'.join(discord.utils.escape_markdown(c.name) for c in categories[:40]) or 'No visible categories.')

    @commands.command(name='channelcount')
    async def channelcount(self, ctx):
        """Count text, voice and category channels."""
        guild = ctx.guild
        await self.display(ctx, 'Channel Counts', f'Text: {len(guild.text_channels)}\nVoice: {len(guild.voice_channels)}\nCategories: {len(guild.categories)}')

    async def _ensure_members(self, ctx):
        if not ctx.guild.chunked:
            try:
                await ctx.guild.chunk(cache=True)
            except (discord.HTTPException, discord.ClientException, TimeoutError):
                await ctx.send(view=error("Couldn't load the server's members."))
                return False
        return True

    async def _role_size(self, ctx, largest):
        if not await self._ensure_members(ctx):
            return
        roles = [r for r in ctx.guild.roles if not r.is_default() and (largest or r.members)]
        if not roles:
            return await self.display(ctx, 'Roles', 'No roles to compare.')
        role = (max if largest else min)(roles, key=lambda r: len(r.members))
        await self.display(ctx, 'Largest Role' if largest else 'Smallest Role',
                           f'{discord.utils.escape_markdown(role.name)} · {len(role.members)} members')

    @commands.command(name='biggestrole')
    async def biggestrole(self, ctx):
        """Find the role with the most members."""
        await self._role_size(ctx, True)

    @commands.command(name='smallestrole')
    async def smallestrole(self, ctx):
        """Find the smallest non-empty role."""
        await self._role_size(ctx, False)

    @commands.command(name='norole')
    async def norole(self, ctx):
        """Count human members without extra roles."""
        if await self._ensure_members(ctx):
            count = sum(not member.bot and len(member.roles) == 1 for member in ctx.guild.members)
            await self.display(ctx, 'Members Without Roles', str(count))

    @commands.command(name='rolecolorlist')
    async def rolecolorlist(self, ctx):
        """List colored roles."""
        roles = sorted((r for r in ctx.guild.roles if not r.is_default() and r.colour.value), key=lambda r: r.position, reverse=True)
        await self.display(ctx, 'Role Colors', '\n'.join(f'{discord.utils.escape_markdown(r.name)} — `{r.colour}`' for r in roles) or 'No colored roles.')

    @commands.command(name='mentionableroles')
    async def mentionableroles(self, ctx):
        """List mentionable roles."""
        await self.display(ctx, 'Mentionable Roles', ', '.join(discord.utils.escape_markdown(r.name) for r in ctx.guild.roles if not r.is_default() and r.mentionable) or 'None.')

    @commands.command(name='hoistedroles')
    async def hoistedroles(self, ctx):
        """List roles displayed separately."""
        await self.display(ctx, 'Hoisted Roles', ', '.join(discord.utils.escape_markdown(r.name) for r in ctx.guild.roles if not r.is_default() and r.hoist) or 'None.')

    @commands.command(name='everyoneperms')
    async def everyoneperms(self, ctx):
        """List permissions granted to everyone."""
        permissions = [name.replace('_', ' ').title() for name, allowed in ctx.guild.default_role.permissions if allowed]
        await self.display(ctx, 'Everyone Permissions', ', '.join(permissions) or 'None.')

    @commands.command(name='vlevel')
    async def vlevel(self, ctx):
        """Show the server's verification level."""
        await self.display(ctx, 'Verification Level', str(ctx.guild.verification_level).replace('_', ' ').title())

    @commands.command(name='cflevel')
    async def cflevel(self, ctx):
        """Show the server's explicit content filter level."""
        await self.display(ctx, 'Content Filter', str(ctx.guild.explicit_content_filter).replace('_', ' ').title())

    @commands.command(name='tierperks')
    async def tierperks(self, ctx):
        """Show the server's current boost tier and limits."""
        guild = ctx.guild
        await self.display(ctx, 'Boost Tier', f'Tier: {guild.premium_tier}\nEmoji slots: {guild.emoji_limit}\nSticker slots: {guild.sticker_limit}\nUpload limit: {guild.filesize_limit / 1048576:g} MiB')

    async def _splash(self, ctx, title, asset):
        if not asset:
            return await ctx.send(view=error('This server has no image of that type.'))
        await ctx.send(view=box(ui.TextDisplay(f'### {title}'), ui.MediaGallery(discord.MediaGalleryItem(media=asset.url))))

    @commands.command(name='splash', aliases=['guildsplash'])
    async def splash(self, ctx):
        """Show the server's invite splash."""
        await self._splash(ctx, 'Invite Splash', ctx.guild.splash)

    @commands.command(name='discoverysplash')
    async def discoverysplash(self, ctx):
        """Show the server's discovery splash."""
        await self._splash(ctx, 'Discovery Splash', ctx.guild.discovery_splash)

    async def _channel_age(self, ctx, newest):
        channels = [c for c in ctx.guild.channels if not isinstance(c, discord.CategoryChannel) and c.permissions_for(ctx.author).view_channel]
        if not channels:
            return await self.display(ctx, 'Channels', 'No visible channels.')
        channel = (max if newest else min)(channels, key=lambda c: c.created_at)
        await self.display(ctx, 'Newest Channel' if newest else 'Oldest Channel', f'{channel.mention} · {discord.utils.format_dt(channel.created_at, "D")}')

    @commands.command(name='oldestchannel')
    async def oldestchannel(self, ctx):
        """Show the oldest visible channel."""
        await self._channel_age(ctx, False)

    @commands.command(name='newestchannel')
    async def newestchannel(self, ctx):
        """Show the newest visible channel."""
        await self._channel_age(ctx, True)

    async def _active_threads(self, ctx):
        try:
            threads = await ctx.guild.active_threads()
        except discord.HTTPException:
            await ctx.send(view=error("Couldn't fetch active threads."))
            return None
        visible = []
        for thread in threads:
            permissions = thread.permissions_for(ctx.author)
            if not permissions.view_channel:
                continue
            if thread.is_private() and not permissions.manage_threads and thread.owner_id != ctx.author.id:
                if not any(member.id == ctx.author.id for member in thread.members):
                    continue
            visible.append(thread)
        return visible

    @commands.command(name='threadlist')
    async def threadlist(self, ctx):
        """List active threads visible to you."""
        threads = await self._active_threads(ctx)
        if threads is not None:
            await self.display(ctx, 'Active Threads', '\n'.join(t.mention for t in threads[:40]) or 'No active threads.')

    @commands.command(name='threadcount')
    async def threadcount(self, ctx):
        """Count active threads visible to you."""
        threads = await self._active_threads(ctx)
        if threads is not None:
            await self.display(ctx, 'Active Threads', str(len(threads)))

    @commands.command(name='inactivethreads')
    async def inactivethreads(self, ctx):
        """Count archived threads in the current channel."""
        if not hasattr(ctx.channel, 'archived_threads'):
            return await ctx.send(view=error('This channel does not support archived threads.'))
        try:
            count = sum([1 async for _ in ctx.channel.archived_threads(limit=None)])
        except discord.HTTPException:
            return await ctx.send(view=error("Couldn't fetch archived threads."))
        await self.display(ctx, 'Archived Threads', str(count))

    @commands.command(name='webhooklist', extras={'perm': 'Manage Webhooks'})
    @commands.has_permissions(manage_webhooks=True)
    @commands.bot_has_permissions(manage_webhooks=True)
    async def webhooklist(self, ctx):
        """List webhook names in the current channel."""
        try:
            hooks = await ctx.channel.webhooks()
        except discord.HTTPException:
            return await ctx.send(view=error("Couldn't fetch webhooks."))
        await self.display(ctx, 'Webhooks', '\n'.join(discord.utils.escape_markdown(h.name or 'Unnamed') for h in hooks) or 'No webhooks.')

    @commands.command(name='sysinfo')
    async def sysinfo(self, ctx):
        """Show basic process and runtime information."""
        memory = psutil.Process().memory_info().rss / 1048576
        await self.display(ctx, 'System Info', f'Python: {platform.python_version()}\nMemory: {memory:.1f} MiB\nPlatform: {platform.system()}')

    @commands.command(name='afklist')
    async def afklist(self, ctx):
        """List AFK members in this server."""
        rows = await db.fetchall('SELECT user_id, reason FROM afk WHERE guild_id=?', ctx.guild.id)
        await self.display(ctx, 'Currently AFK', '\n'.join(f'<@{uid}> — {reason}' for uid, reason in rows) or 'No AFK members.')


async def setup(bot):
    await bot.add_cog(ServerExtras(bot))
