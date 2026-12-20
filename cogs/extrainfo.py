"""Additional server, member and formatting information."""
import asyncio
import datetime
import re

import discord
from discord import ui
from discord.ext import commands

from utils.ui import box, error


async def display(ctx, title, content):
    await ctx.send(view=box(ui.TextDisplay(f'### {title}\n{content}'[:3900])),
                   allowed_mentions=discord.AllowedMentions.none())


class ExtraInfo(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def ensure_members(self, ctx):
        if ctx.guild.chunked:
            return True
        try:
            await ctx.guild.chunk(cache=True)
            return True
        except (discord.DiscordException, asyncio.TimeoutError):
            await ctx.send(view=error('I could not load the server member list.'))
            return False

    @commands.command(name='emojiinfo', extras={'usage': 'emojiinfo <emoji|name>'})
    @commands.guild_only()
    async def emojiinfo(self, ctx, *, query: str):
        """Show details about an emoji in this server."""
        query = query.strip()
        emoji = next((item for item in ctx.guild.emojis if query == item.name or str(item.id) in query), None)
        if not emoji:
            return await ctx.send(view=error('Emoji not found.'))
        await display(ctx, discord.utils.escape_markdown(emoji.name),
                      f'{emoji} · ID: `{emoji.id}`\nAnimated: **{emoji.animated}**\nCreated: <t:{int(emoji.created_at.timestamp())}:R>')

    @commands.command(name='stickerinfo', extras={'usage': 'stickerinfo <name>'})
    @commands.guild_only()
    async def stickerinfo(self, ctx, *, name: str):
        """Show details about a server sticker."""
        sticker = next((item for item in ctx.guild.stickers if item.name.casefold() == name.casefold()), None)
        if not sticker:
            return await ctx.send(view=error('Sticker not found.'))
        await display(ctx, discord.utils.escape_markdown(sticker.name),
                      f'{sticker.description or "No description"}\nID: `{sticker.id}` · Format: {sticker.format.name}')

    @commands.command(name='stickers')
    @commands.guild_only()
    async def stickers(self, ctx):
        """List server stickers and their descriptions."""
        lines = [f'**{discord.utils.escape_markdown(s.name)}** — {s.description or "No description"}' for s in ctx.guild.stickers]
        await display(ctx, f'Stickers ({len(lines)})', '\n'.join(lines) or 'No custom stickers.')

    @commands.command(name='joined', extras={'usage': 'joined [user]'})
    @commands.guild_only()
    async def joined(self, ctx, member: discord.Member = None):
        """Show when a member joined the server."""
        member = member or ctx.author
        if not member.joined_at:
            return await ctx.send(view=error('Join date is unavailable.'))
        await display(ctx, 'Joined', f'**{discord.utils.escape_markdown(member.display_name)}** joined <t:{int(member.joined_at.timestamp())}:R>.')

    @commands.command(name='created', extras={'usage': 'created [user]'})
    async def created(self, ctx, user: discord.User = None):
        """Show when a Discord account was created."""
        user = user or ctx.author
        await display(ctx, 'Created', f'**{discord.utils.escape_markdown(user.display_name)}** was created <t:{int(user.created_at.timestamp())}:R>.')

    @commands.command(name='serverage')
    @commands.guild_only()
    async def serverage(self, ctx):
        """Show the server's age."""
        created = ctx.guild.created_at
        days = max(0, (discord.utils.utcnow() - created).days)
        await display(ctx, 'Server Age', f'**{days} days** · Created <t:{int(created.timestamp())}:R>')

    @commands.command(name='snowflake', extras={'usage': 'snowflake <id>'})
    async def snowflake(self, ctx, snowflake: int):
        """Show the creation time encoded in a Discord ID."""
        if not 0 <= snowflake <= (1 << 64) - 1:
            return await ctx.send(view=error('Enter a valid Discord ID.'))
        milliseconds = (snowflake >> 22) + 1420070400000
        await display(ctx, 'Snowflake', f'`{snowflake}`\nCreated: <t:{milliseconds // 1000}:F>\nTimestamp: `{milliseconds}`')

    @commands.command(name='timestamp', extras={'usage': 'timestamp [ISO date]'})
    async def timestamp(self, ctx, *, value: str = None):
        """Create Discord timestamp formats from an ISO date or time."""
        try:
            when = datetime.datetime.fromisoformat(value.replace('Z', '+00:00')) if value else discord.utils.utcnow()
            if when.tzinfo is None:
                when = when.replace(tzinfo=datetime.timezone.utc)
            stamp = int(when.timestamp())
        except (ValueError, OverflowError, OSError):
            return await ctx.send(view=error('Enter a valid ISO date or time.'))
        await display(ctx, 'Timestamps', '\n'.join(f'`<t:{stamp}{suffix}>` → <t:{stamp}{suffix}>' for suffix in ('', ':R', ':F', ':D')))

    @commands.command(name='charinfo', extras={'usage': 'charinfo <text>'})
    async def charinfo(self, ctx, *, value: str):
        """Show Unicode code points for the first ten characters."""
        await display(ctx, 'Characters', '\n'.join(f'`{ch}` — U+{ord(ch):04X} — {ord(ch)}' for ch in value[:10]))

    @commands.command(name='color', extras={'usage': 'color <hex>'})
    async def color(self, ctx, value: str):
        """Show a hexadecimal colour as RGB and decimal values."""
        value = value.removeprefix('#')
        if not re.fullmatch(r'[0-9a-fA-F]{6}', value):
            return await ctx.send(view=error('Enter a six-digit hexadecimal colour.'))
        number = int(value, 16)
        await display(ctx, f'#{value.upper()}', f'RGB: `{number >> 16}, {(number >> 8) & 255}, {number & 255}`\nDecimal: `{number}`')

    @commands.command(name='hex', extras={'usage': 'hex <colour>'})
    async def hex(self, ctx, *, colour: str):
        """Look up a common colour's hexadecimal value."""
        colors = {'red':'FF0000', 'blue':'0000FF', 'green':'00FF00', 'yellow':'FFFF00', 'purple':'800080',
                  'orange':'FFA500', 'pink':'FFC0CB', 'white':'FFFFFF', 'black':'000000', 'cyan':'00FFFF',
                  'gold':'FFD700', 'silver':'C0C0C0'}
        value = colors.get(colour.strip().lower())
        if not value:
            return await ctx.send(view=error('Colour not found.'))
        await display(ctx, 'Colour', f'{discord.utils.escape_markdown(colour)} = **#{value}**')

    @commands.command(name='id', extras={'usage': 'id [user|role|channel]'})
    async def id(self, ctx):
        """Show mentioned entity IDs, or your current IDs."""
        message = ctx.message
        items = [*message.mentions, *message.role_mentions, *message.channel_mentions]
        if items:
            item = items[0]
            return await display(ctx, 'ID', f'**{discord.utils.escape_markdown(item.name)}** — `{item.id}`')
        guild = f' · Server: `{ctx.guild.id}`' if ctx.guild else ''
        await display(ctx, 'IDs', f'Your ID: `{ctx.author.id}`{guild} · Channel: `{ctx.channel.id}`')

    @commands.command(name='joincount')
    @commands.guild_only()
    async def joincount(self, ctx):
        """Count members who joined in the last 24 hours."""
        if not await self.ensure_members(ctx):
            return
        cutoff = discord.utils.utcnow() - datetime.timedelta(days=1)
        count = sum(member.joined_at is not None and member.joined_at > cutoff for member in ctx.guild.members)
        await display(ctx, 'Recent Joins', f'**{count}** members joined in the last 24 hours.')

    @commands.command(name='rolecount', extras={'usage': 'rolecount <role>'})
    @commands.guild_only()
    async def rolecount(self, ctx, role: discord.Role):
        """Count members with a role."""
        if not await self.ensure_members(ctx):
            return
        await display(ctx, 'Role Count', f'**{discord.utils.escape_markdown(role.name)}**: **{len(role.members)}** members.')

    @commands.command(name='onlinecount')
    @commands.guild_only()
    async def onlinecount(self, ctx):
        """Count members by presence."""
        if not self.bot.intents.presences:
            return await ctx.send(view=error('Presence tracking is not enabled.'))
        if not await self.ensure_members(ctx):
            return
        counts = {status: sum(member.status == status for member in ctx.guild.members) for status in (discord.Status.online, discord.Status.idle, discord.Status.dnd)}
        await display(ctx, 'Online Members', f'{counts[discord.Status.online]} online · {counts[discord.Status.idle]} idle · {counts[discord.Status.dnd]} dnd')

    async def member_list(self, ctx, kind):
        if not await self.ensure_members(ctx):
            return
        if kind == 'Admins':
            members = [m for m in ctx.guild.members if not m.bot and m.guild_permissions.administrator]
        elif kind == 'Moderators':
            members = [m for m in ctx.guild.members if not m.bot and not m.guild_permissions.administrator and
                       (m.guild_permissions.kick_members or m.guild_permissions.ban_members)]
        else:
            members = [m for m in ctx.guild.members if m.bot]
        names = '\n'.join(discord.utils.escape_markdown(m.display_name) for m in members)
        await display(ctx, f'{kind} ({len(members)})', names or 'None.')

    @commands.command(name='admins')
    @commands.guild_only()
    async def admins(self, ctx):
        """List administrators in this server."""
        await self.member_list(ctx, 'Admins')

    @commands.command(name='mods')
    @commands.guild_only()
    async def mods(self, ctx):
        """List members with moderation permissions."""
        await self.member_list(ctx, 'Moderators')

    @commands.command(name='bots')
    @commands.guild_only()
    async def bots(self, ctx):
        """List bots in this server."""
        await self.member_list(ctx, 'Bots')

    @commands.command(name='find', extras={'usage': 'find <name>'})
    @commands.guild_only()
    async def find(self, ctx, *, query: str):
        """Find server members by name."""
        if not await self.ensure_members(ctx):
            return
        query = query.casefold()
        members = [m for m in ctx.guild.members if query in m.name.casefold() or query in m.display_name.casefold()][:10]
        lines = '\n'.join(f'{discord.utils.escape_markdown(m.display_name)} (`{m.id}`)' for m in members)
        await display(ctx, 'Members', lines or 'No members found.')

    @commands.command(name='memberpos', extras={'usage': 'memberpos [user]'})
    @commands.guild_only()
    async def memberpos(self, ctx, member: discord.Member = None):
        """Show a member's join position."""
        if not await self.ensure_members(ctx):
            return
        member = member or ctx.author
        ordered = sorted((m for m in ctx.guild.members if m.joined_at), key=lambda m: (m.joined_at, m.id))
        position = next((i for i, item in enumerate(ordered, 1) if item.id == member.id), None)
        await display(ctx, 'Join Position', f'**{discord.utils.escape_markdown(member.display_name)}**: {position or "Unknown"}')

    @commands.command(name='channellist')
    @commands.guild_only()
    async def channellist(self, ctx):
        """List channels visible to you, grouped by category."""
        rows = []
        categories = [None, *sorted(ctx.guild.categories, key=lambda c: c.position)]
        for category in categories:
            channels = sorted((ch for ch in ctx.guild.channels if not isinstance(ch, discord.CategoryChannel) and
                               ch.category_id == (category.id if category else None) and ch.permissions_for(ctx.author).view_channel),
                              key=lambda ch: ch.position)
            if channels:
                heading = category.name if category and category.permissions_for(ctx.author).view_channel else 'No Category'
                rows.append(f'**{discord.utils.escape_markdown(heading)}**')
                rows.extend(f'• {discord.utils.escape_markdown(ch.name)}' for ch in channels)
        await display(ctx, 'Channels', '\n'.join(rows) or 'No visible channels.')

    @commands.command(name='voicelist')
    @commands.guild_only()
    async def voicelist(self, ctx):
        """List occupied voice channels visible to you."""
        rows = []
        for channel in ctx.guild.voice_channels:
            if channel.members and channel.permissions_for(ctx.author).view_channel:
                names = ', '.join(discord.utils.escape_markdown(m.display_name) for m in channel.members)
                rows.append(f'**{discord.utils.escape_markdown(channel.name)}** — {names}')
        await display(ctx, 'Voice Channels', '\n'.join(rows) or 'No occupied voice channels.')

    @commands.command(name='serverfeatures')
    @commands.guild_only()
    async def serverfeatures(self, ctx):
        """List features enabled for this server."""
        await display(ctx, 'Server Features', ', '.join(ctx.guild.features) or 'None.')

    @commands.command(name='channelpermissions', extras={'usage': 'channelpermissions [channel] [user]'})
    @commands.guild_only()
    async def channelpermissions(self, ctx, channel: discord.TextChannel | None = None, member: discord.Member = None):
        """Show a member's permissions in a visible channel."""
        channel, member = channel or ctx.channel, member or ctx.author
        if not channel.permissions_for(ctx.author).view_channel:
            return await ctx.send(view=error('You cannot view that channel.'))
        permissions = [name.replace('_', ' ').title() for name, enabled in channel.permissions_for(member) if enabled]
        await display(ctx, 'Channel Permissions', ', '.join(permissions) or 'None.')

    @commands.command(name='userperms', aliases=['permissions2'], extras={'usage': 'userperms [user]'})
    @commands.guild_only()
    async def userperms(self, ctx, member: discord.Member = None):
        """Show a member's server permissions."""
        member = member or ctx.author
        permissions = [name.replace('_', ' ').title() for name, enabled in member.guild_permissions if enabled]
        await display(ctx, 'Server Permissions', ', '.join(permissions) or 'None.')

    @commands.command(name='botperms')
    @commands.guild_only()
    async def botperms(self, ctx):
        """Show the bot's server permissions."""
        await ExtraInfo.userperms.callback(self, ctx, ctx.guild.me)

    @commands.command(name='servericon', aliases=['sicon', 'guildicon', 'serveravatar'])
    @commands.guild_only()
    async def servericon(self, ctx):
        """Show the server icon."""
        if not ctx.guild.icon:
            return await ctx.send(view=error('This server has no icon.'))
        url = str(ctx.guild.icon.with_size(1024).url)
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.TextDisplay('### Server Icon'), ui.MediaGallery(discord.MediaGalleryItem(media=url))))
        await ctx.send(view=view)

    @commands.command(name='boostinfo', aliases=['boosters'])
    @commands.guild_only()
    async def boostinfo(self, ctx):
        """List server boosters."""
        if not await self.ensure_members(ctx):
            return
        members = [member for member in ctx.guild.members if member.premium_since]
        text = '\n'.join(f'{discord.utils.escape_markdown(m.display_name)} — <t:{int(m.premium_since.timestamp())}:R>' for m in members)
        await display(ctx, f'Boosters ({len(members)})', text or 'No boosters.')

    @commands.command(name='roleall', aliases=['roles'])
    @commands.guild_only()
    async def roleall(self, ctx):
        """List server roles and member counts."""
        if not await self.ensure_members(ctx):
            return
        roles = sorted(ctx.guild.roles, key=lambda role: role.position, reverse=True)
        lines = [f'{discord.utils.escape_markdown(role.name)} — {len(role.members)}' for role in roles[:20]]
        await display(ctx, f'Roles ({len(roles)})', '\n'.join(lines) or 'No roles.')

    @commands.command(name='inrole', extras={'usage': 'inrole <role>'})
    @commands.guild_only()
    async def inrole(self, ctx, *, role: discord.Role):
        """List members of a role."""
        if not await self.ensure_members(ctx):
            return
        names = ', '.join(discord.utils.escape_markdown(m.display_name) for m in role.members[:30])
        await display(ctx, f'{discord.utils.escape_markdown(role.name)} ({len(role.members)})', names or 'No members.')

    async def joined_list(self, ctx, count, newest):
        if not await self.ensure_members(ctx):
            return
        count = min(max(count, 1), 20)
        members = sorted((m for m in ctx.guild.members if m.joined_at), key=lambda m: m.joined_at, reverse=newest)[:count]
        lines = [f'**{discord.utils.escape_markdown(m.display_name)}** — <t:{int(m.joined_at.timestamp())}:R>' for m in members]
        await display(ctx, 'Newest Members' if newest else 'Oldest Members', '\n'.join(lines) or 'No members found.')

    @commands.command(name='newmembers', extras={'usage': 'newmembers [count]'})
    @commands.guild_only()
    async def newmembers(self, ctx, count: int = 10):
        """List the newest members."""
        await self.joined_list(ctx, count, True)

    @commands.command(name='oldmembers', extras={'usage': 'oldmembers [count]'})
    @commands.guild_only()
    async def oldmembers(self, ctx, count: int = 10):
        """List the earliest members."""
        await self.joined_list(ctx, count, False)

    @commands.command(name='stafflist')
    @commands.guild_only()
    async def stafflist(self, ctx):
        """List members who can moderate."""
        if not await self.ensure_members(ctx):
            return
        members = [m for m in ctx.guild.members if not m.bot and m.guild_permissions.moderate_members]
        lines = [f'{discord.utils.escape_markdown(m.display_name)} — {discord.utils.escape_markdown(m.top_role.name)}' for m in members]
        await display(ctx, f'Staff ({len(members)})', '\n'.join(lines) or 'No staff found.')

    @commands.command(name='bans', aliases=['banlist'], extras={'perm': 'Ban Members'})
    @commands.guild_only()
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_guild_permissions(ban_members=True)
    async def bans(self, ctx):
        """List banned users and reasons."""
        try:
            entries = [entry async for entry in ctx.guild.bans(limit=20)]
        except discord.HTTPException:
            return await ctx.send(view=error('I could not load the ban list.'))
        lines = [f'{discord.utils.escape_markdown(e.user.name)} — {discord.utils.escape_markdown(e.reason or "No reason")}' for e in entries]
        await display(ctx, 'Banned Users', '\n'.join(lines) or 'No banned users.')

    @commands.command(name='guild')
    @commands.guild_only()
    async def guild(self, ctx):
        """Show additional server details."""
        guild = ctx.guild
        vanity = f'discord.gg/{guild.vanity_url_code}' if guild.vanity_url_code else 'None'
        features = ', '.join(guild.features[:5]) or 'None'
        await display(ctx, discord.utils.escape_markdown(guild.name),
                      f'Vanity: {vanity}\nFeatures: {features}\nNSFW level: {guild.nsfw_level}\nLocale: {guild.preferred_locale}\n'
                      f'Partnered: {"PARTNERED" in guild.features} · Verified: {"VERIFIED" in guild.features}')

    @commands.command(name='guildstats')
    @commands.guild_only()
    async def guildstats(self, ctx):
        """Show member and channel counts."""
        if not await self.ensure_members(ctx):
            return
        bots = sum(m.bot for m in ctx.guild.members)
        total = ctx.guild.member_count or len(ctx.guild.members)
        online = sum(m.status != discord.Status.offline for m in ctx.guild.members) if self.bot.intents.presences else None
        await display(ctx, 'Server Stats', f'Humans: **{total-bots}** · Bots: **{bots}**\n'
                      f'Online: **{online if online is not None else "Unavailable"}**\n'
                      f'Text channels: **{len(ctx.guild.text_channels)}** · Voice channels: **{len(ctx.guild.voice_channels)}**')


async def setup(bot):
    await bot.add_cog(ExtraInfo(bot))
