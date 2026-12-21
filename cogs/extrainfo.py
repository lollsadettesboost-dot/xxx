"""Additional server, member and formatting information."""
import asyncio
import colorsys
import datetime
import io
import re
import unicodedata

import discord
from discord import ui
from discord.ext import commands
from PIL import Image

from cogs.serverextras import send_role_list
from utils import emojis as E
from utils.ui import box, error, neutral_box, sep
from utils.pagination import ResultsView


async def display(ctx, title, content):
    await ctx.send(view=neutral_box(ui.TextDisplay(f'### {title}\n{content}'[:3900])),
                   allowed_mentions=discord.AllowedMentions.none())


class ColorView(ui.LayoutView):
    def __init__(self, owner_id, number, title, *, expanded=False, image=True):
        super().__init__(timeout=600)
        self.owner_id, self.number, self.title, self.expanded, self.image = owner_id, number, title, expanded, image
        red, green, blue = number >> 16, (number >> 8) & 255, number & 255
        hue, lightness, saturation = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)
        text = (f'**Hex** `#{number:06X}`\n**RGB** `{red}, {green}, {blue}`\n'
                f'**HSL** `{round(hue * 360)}°, {round(saturation * 100)}%, {round(lightness * 100)}%`\n'
                f'**Number** `{number}`')
        toggle = ui.Button(emoji=E.UI_COLLAPSE if expanded else E.UI_EXPAND, style=discord.ButtonStyle.secondary)
        toggle.callback = self.toggle
        details = '**Shades**\n-# Lighter and darker versions'
        shade_text = ''
        if expanded:
            shades = self.shades(number)
            websafe = tuple(round(channel / 51) * 51 for channel in (red, green, blue))
            shade_text = ' '.join(f'`#{r:02X}{g:02X}{b:02X}`' for r, g, b in shades)
            shade_text += f'\n-# Closest websafe color `#{websafe[0]:02X}{websafe[1]:02X}{websafe[2]:02X}`'
        children = []
        if image:
            children.append(ui.MediaGallery(discord.MediaGalleryItem(media='attachment://color.png')))
        children.extend((ui.TextDisplay(f'### {title}'), ui.TextDisplay(text),
                         ui.Section(ui.TextDisplay(details), accessory=toggle)))
        if image and expanded:
            children.append(ui.MediaGallery(*(discord.MediaGalleryItem(media=f'attachment://shade-{index}.png')
                                               for index in range(4))))
        if expanded:
            children.append(ui.TextDisplay(shade_text))
        self.add_item(ui.Container(*children, accent_colour=number))

    @staticmethod
    def shades(number):
        rgb = (number >> 16, (number >> 8) & 255, number & 255)
        return [tuple(int(channel * (1 - amount) + target * amount + 0.5) for channel in rgb)
                for target, amount in ((255, .4), (255, .2), (0, .2), (0, .4))]

    @staticmethod
    def file(rgb, filename, size):
        image = io.BytesIO()
        Image.new('RGB', size, rgb).save(image, format='PNG')
        image.seek(0)
        return discord.File(image, filename=filename)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    async def toggle(self, interaction):
        expanded = not self.expanded
        attachments = []
        if self.image:
            rgb = (self.number >> 16, (self.number >> 8) & 255, self.number & 255)
            attachments.append(self.file(rgb, 'color.png', (512, 128)))
            if expanded:
                attachments.extend(self.file(rgb, f'shade-{index}.png', (256, 256))
                                   for index, rgb in enumerate(self.shades(self.number)))
        await interaction.response.edit_message(
            view=ColorView(self.owner_id, self.number, self.title, expanded=expanded, image=self.image),
            attachments=attachments,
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
        created = int(emoji.created_at.timestamp())
        await display(ctx, f'Emoji · {discord.utils.escape_markdown(emoji.name)}',
                      f'{emoji}\n**ID** `{emoji.id}`\n**Animated** {"Yes" if emoji.animated else "No"}\n'
                      f'**Created** <t:{created}:F> · <t:{created}:R>')

    @commands.command(name='stickerinfo', extras={'usage': 'stickerinfo <name>'})
    @commands.guild_only()
    async def stickerinfo(self, ctx, *, name: str):
        """Show details about a server sticker."""
        sticker = next((item for item in ctx.guild.stickers if item.name.casefold() == name.casefold()), None)
        if not sticker:
            return await ctx.send(view=error('Sticker not found.'))
        description = discord.utils.escape_mentions(discord.utils.escape_markdown(sticker.description or 'No description'))
        await display(ctx, f'Sticker · {discord.utils.escape_markdown(sticker.name)}',
                      f'{description}\n**ID** `{sticker.id}`\n**Format** `{sticker.format.name}`\n'
                      f'**Created** <t:{int(sticker.created_at.timestamp())}:R>')

    @commands.command(name='stickers')
    @commands.guild_only()
    async def stickers(self, ctx):
        """List server stickers and their descriptions."""
        stickers = ctx.guild.stickers
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(s.name)}** · `{s.id}`\n'
                 f'{discord.utils.escape_mentions(discord.utils.escape_markdown(s.description or "No description"))[:200]}'
                 for i, s in enumerate(stickers, 1)]
        await ctx.send(view=ResultsView(ctx, 'Server stickers', f'{len(lines)} stickers', lines),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='joined', extras={'usage': 'joined [user]'})
    @commands.guild_only()
    async def joined(self, ctx, member: discord.Member = None):
        """Show when a member joined the server."""
        member = member or ctx.author
        if not member.joined_at:
            return await ctx.send(view=error('Join date is unavailable.'))
        stamp = int(member.joined_at.timestamp())
        await display(ctx, 'Joined', f'**{discord.utils.escape_markdown(member.display_name)}** · `{member.id}`\n'
                      f'**Joined** <t:{stamp}:F> · <t:{stamp}:R>')

    @commands.command(name='created', extras={'usage': 'created [user]'})
    async def created(self, ctx, user: discord.User = None):
        """Show when a Discord account was created."""
        user = user or ctx.author
        stamp = int(user.created_at.timestamp())
        await display(ctx, 'Account created', f'**{discord.utils.escape_markdown(user.display_name)}** · `{user.id}`\n'
                      f'**Created** <t:{stamp}:F> · <t:{stamp}:R>')

    @commands.command(name='serverage')
    @commands.guild_only()
    async def serverage(self, ctx):
        """Show the server's age."""
        created = ctx.guild.created_at
        days = max(0, (discord.utils.utcnow() - created).days)
        stamp = int(created.timestamp())
        await display(ctx, 'Server age', f'**{discord.utils.escape_markdown(ctx.guild.name)}** · `{ctx.guild.id}`\n'
                      f'**Age** `{days:,}` days · <t:{stamp}:R>\n**Created** <t:{stamp}:F>')

    @commands.command(name='snowflake', extras={'usage': 'snowflake <id>'})
    async def snowflake(self, ctx, snowflake: int):
        """Show the creation time encoded in a Discord ID."""
        if not 0 <= snowflake <= (1 << 64) - 1:
            return await ctx.send(view=error('Enter a valid Discord ID.'))
        milliseconds = (snowflake >> 22) + 1420070400000
        await display(ctx, 'Snowflake', f'**ID** `{snowflake}`\n**Created** <t:{milliseconds // 1000}:F> · '
                      f'<t:{milliseconds // 1000}:R>\n**Unix milliseconds** `{milliseconds}`')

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
        await display(ctx, 'Timestamps', f'**Unix time** `{stamp}`\n' +
                      '\n'.join(f'`<t:{stamp}{suffix}>` → <t:{stamp}{suffix}>' for suffix in ('', ':R', ':F', ':D', ':d', ':T', ':t')))

    @commands.command(name='charinfo', extras={'usage': 'charinfo <text>'})
    async def charinfo(self, ctx, *, value: str):
        """Show Unicode code points for the first ten characters."""
        lines = [f'`{repr(ch)[1:-1].replace(chr(96), chr(180))}` · U+{ord(ch):04X} · `{ord(ch)}`\n'
                 f'-# {unicodedata.name(ch, "Unknown")}' for ch in value[:10]]
        await display(ctx, 'Characters', f'{len(value[:10])} of {len(value)} characters\n' + '\n'.join(lines))

    @commands.command(name='color', extras={'usage': 'color [hex|member]'})
    async def color(self, ctx, value: str = None):
        """Show your display color, a member's color, or a hexadecimal color."""
        target = None
        if value is None:
            target = ctx.author
        elif re.fullmatch(r'#?[0-9a-fA-F]{6}', value):
            number = int(value.removeprefix('#'), 16)
        elif getattr(ctx, 'guild', None) and not value.startswith('#'):
            try:
                target = await commands.MemberConverter().convert(ctx, value)
            except commands.BadArgument:
                return await ctx.send(view=error('Enter a six-digit hexadecimal colour or a valid member.'))
        else:
            return await ctx.send(view=error('Enter a six-digit hexadecimal colour.'))
        if target is not None:
            colour = getattr(target, 'display_color', None) or getattr(target, 'color', None)
            if colour is None:
                return await ctx.send(view=error('Your display color is unavailable here.'))
            number = colour.value
            name = discord.utils.escape_mentions(discord.utils.escape_markdown(target.display_name))
            title = f"{name}'s color"
        else:
            title = 'Color'
        view = ColorView(ctx.author.id, number, title)
        try:
            await ctx.send(view=view, file=ColorView.file((number >> 16, (number >> 8) & 255, number & 255),
                                                        'color.png', (512, 128)),
                           allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await ctx.send(view=ColorView(ctx.author.id, number, title, image=False),
                           allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='hex', extras={'usage': 'hex <colour>'})
    async def hex(self, ctx, *, colour: str):
        """Look up a common colour's hexadecimal value."""
        colors = {'red':'FF0000', 'blue':'0000FF', 'green':'00FF00', 'yellow':'FFFF00', 'purple':'800080',
                  'orange':'FFA500', 'pink':'FFC0CB', 'white':'FFFFFF', 'black':'000000', 'cyan':'00FFFF',
                  'gold':'FFD700', 'silver':'C0C0C0'}
        value = colors.get(colour.strip().lower())
        if not value:
            return await ctx.send(view=error('Colour not found.'))
        await display(ctx, 'Colour lookup', f'**Name** {discord.utils.escape_markdown(colour)}\n**Hex** `#{value}`')

    @commands.command(name='id', extras={'usage': 'id [user|role|channel]'})
    async def id(self, ctx):
        """Show mentioned entity IDs, or your current IDs."""
        message = ctx.message
        items = [*message.mentions, *message.role_mentions, *message.channel_mentions]
        if items:
            item = items[0]
            return await display(ctx, 'ID lookup', f'**Name** {discord.utils.escape_markdown(item.name)}\n**ID** `{item.id}`')
        guild = f'\n**Server** `{ctx.guild.id}`' if ctx.guild else ''
        await display(ctx, 'Your IDs', f'**User** `{ctx.author.id}`{guild}\n**Channel** `{ctx.channel.id}`')

    @commands.command(name='joincount')
    @commands.guild_only()
    async def joincount(self, ctx):
        """Count members who joined in the last 24 hours."""
        if not await self.ensure_members(ctx):
            return
        cutoff = discord.utils.utcnow() - datetime.timedelta(days=1)
        count = sum(member.joined_at is not None and member.joined_at > cutoff for member in ctx.guild.members)
        await display(ctx, 'Recent joins', f'**{count}** members joined in the last 24 hours.\n'
                      f'-# Since <t:{int(cutoff.timestamp())}:F>')

    @commands.command(name='rolecount', extras={'usage': 'rolecount <role>'})
    @commands.guild_only()
    async def rolecount(self, ctx, role: discord.Role):
        """Count members with a role."""
        if not await self.ensure_members(ctx):
            return
        await display(ctx, 'Role members', f'**{discord.utils.escape_markdown(role.name)}** · `{role.id}`\n'
                      f'👥 **Members** `{len(role.members):,}`')

    @commands.command(name='onlinecount')
    @commands.guild_only()
    async def onlinecount(self, ctx):
        """Count members by presence."""
        if not self.bot.intents.presences:
            return await ctx.send(view=error('Presence tracking is not enabled.'))
        if not await self.ensure_members(ctx):
            return
        statuses = (discord.Status.online, discord.Status.idle, discord.Status.dnd, discord.Status.offline)
        counts = {status: sum(member.status == status for member in ctx.guild.members) for status in statuses}
        await display(ctx, 'Member presence', f'🟢 **Online** `{counts[discord.Status.online]}`\n'
                      f'🌙 **Idle** `{counts[discord.Status.idle]}`\n🔴 **Do not disturb** `{counts[discord.Status.dnd]}`\n'
                      f'⚫ **Offline or invisible** `{counts[discord.Status.offline]}`')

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
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(m.display_name)}** · `{m.id}`'
                 for i, m in enumerate(members, 1)]
        await ctx.send(view=ResultsView(ctx, kind, f'{len(members)} members', lines),
                       allowed_mentions=discord.AllowedMentions.none())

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
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(m.display_name)}** · `{m.id}`' for i, m in enumerate(members, 1)]
        await ctx.send(view=ResultsView(ctx, 'Member search', f'{len(members)} matches (up to 10)', lines),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='memberpos', extras={'usage': 'memberpos [user]'})
    @commands.guild_only()
    async def memberpos(self, ctx, member: discord.Member = None):
        """Show a member's join position."""
        if not await self.ensure_members(ctx):
            return
        member = member or ctx.author
        ordered = sorted((m for m in ctx.guild.members if m.joined_at), key=lambda m: (m.joined_at, m.id))
        position = next((i for i, item in enumerate(ordered, 1) if item.id == member.id), None)
        await display(ctx, 'Join position', f'**{discord.utils.escape_markdown(member.display_name)}** · `{member.id}`\n'
                      f'**Position** `{position if position is not None else "Unknown"}`\n'
                      f'-# Based on {len(ordered):,} members with a known join date.')

    @commands.command(name='channellist')
    @commands.guild_only()
    async def channellist(self, ctx):
        """List channels visible to you, grouped by category."""
        rows, count = [], 0
        categories = [None, *sorted(ctx.guild.categories, key=lambda c: c.position)]
        for category in categories:
            channels = sorted((ch for ch in ctx.guild.channels if not isinstance(ch, discord.CategoryChannel) and
                               ch.category_id == (category.id if category else None) and ch.permissions_for(ctx.author).view_channel),
                              key=lambda ch: ch.position)
            if channels:
                count += len(channels)
                heading = category.name if category and category.permissions_for(ctx.author).view_channel else 'No Category'
                rows.append(f'**{discord.utils.escape_markdown(heading)}**')
                rows.extend(f'• {discord.utils.escape_markdown(ch.name)}' for ch in channels)
        await display(ctx, 'Channels', f'{count} visible channels\n' + ('\n'.join(rows) or 'No visible channels.'))

    @commands.command(name='voicelist')
    @commands.guild_only()
    async def voicelist(self, ctx):
        """List occupied voice channels visible to you."""
        rows = []
        for channel in ctx.guild.voice_channels:
            if channel.members and channel.permissions_for(ctx.author).view_channel:
                names = ', '.join(discord.utils.escape_markdown(m.display_name) for m in channel.members)
                rows.append(f'**{discord.utils.escape_markdown(channel.name)}** · {len(channel.members)} connected\n{names}')
        await display(ctx, 'Voice channels', f'{len(rows)} occupied visible channels\n' + ('\n'.join(rows) or 'No occupied voice channels.'))

    @commands.command(name='serverfeatures')
    @commands.guild_only()
    async def serverfeatures(self, ctx):
        """List features enabled for this server."""
        lines = [f'`{i:02}` {discord.utils.escape_markdown(feature.replace("_", " ").title())}'
                 for i, feature in enumerate(sorted(ctx.guild.features), 1)]
        await ctx.send(view=ResultsView(ctx, 'Server features', f'{len(lines)} enabled', lines),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='channelpermissions', extras={'usage': 'channelpermissions [channel] [user]'})
    @commands.guild_only()
    async def channelpermissions(self, ctx, channel: discord.TextChannel | None = None, member: discord.Member = None):
        """Show a member's permissions in a visible channel."""
        channel, member = channel or ctx.channel, member or ctx.author
        if not channel.permissions_for(ctx.author).view_channel:
            return await ctx.send(view=error('You cannot view that channel.'))
        permissions = [name.replace('_', ' ').title() for name, enabled in channel.permissions_for(member) if enabled]
        await display(ctx, 'Channel permissions', f'**Channel** #{discord.utils.escape_markdown(channel.name)}\n'
                      f'**Member** {discord.utils.escape_markdown(member.display_name)} · {len(permissions)} permissions\n'
                      + (', '.join(f'`{permission}`' for permission in permissions) or 'None.'))

    @commands.command(name='userperms', aliases=['permissions2'], extras={'usage': 'userperms [user]'})
    @commands.guild_only()
    async def userperms(self, ctx, member: discord.Member = None):
        """Show a member's server permissions."""
        member = member or ctx.author
        permissions = [name.replace('_', ' ').title() for name, enabled in member.guild_permissions if enabled]
        await display(ctx, 'Server permissions', f'**Member** {discord.utils.escape_markdown(member.display_name)} · '
                      f'{len(permissions)} permissions\n' + (', '.join(f'`{permission}`' for permission in permissions) or 'None.'))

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
        view.add_item(ui.Container(ui.TextDisplay(f'### Server icon\n{discord.utils.escape_markdown(ctx.guild.name)}'),
                                   ui.MediaGallery(discord.MediaGalleryItem(media=url)), ui.Separator(),
                                   ui.ActionRow(ui.Button(label='Download', url=url, style=discord.ButtonStyle.link))))
        await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='boostinfo', aliases=['boosters'])
    @commands.guild_only()
    async def boostinfo(self, ctx):
        """List server boosters."""
        if not await self.ensure_members(ctx):
            return
        members = [member for member in ctx.guild.members if member.premium_since]
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(m.display_name)}** · `{m.id}`\n'
                 f'Boosting <t:{int(m.premium_since.timestamp())}:R>' for i, m in enumerate(members, 1)]
        await ctx.send(view=ResultsView(ctx, 'Server boosters', f'{len(members)} boosters', lines),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='roleall')
    @commands.guild_only()
    async def roleall(self, ctx):
        """List server roles and member counts."""
        if not await self.ensure_members(ctx):
            return
        roles = sorted(ctx.guild.roles, key=lambda role: role.position, reverse=True)
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(role.name)}** · `{role.id}` · {len(role.members)} members'
                 for i, role in enumerate(roles, 1)]
        await ctx.send(view=ResultsView(ctx, 'Server roles', f'{len(roles)} roles', lines),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='roles')
    @commands.guild_only()
    async def roles(self, ctx):
        """List server roles by position with their IDs."""
        await send_role_list(ctx)

    @commands.command(name='inrole', extras={'usage': 'inrole <role>'})
    @commands.guild_only()
    async def inrole(self, ctx, *, role: discord.Role):
        """List members of a role."""
        if not await self.ensure_members(ctx):
            return
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(m.display_name)}** · `{m.id}`'
                 for i, m in enumerate(role.members, 1)]
        await ctx.send(view=ResultsView(ctx, discord.utils.escape_markdown(role.name), f'{len(lines)} members', lines),
                       allowed_mentions=discord.AllowedMentions.none())

    async def joined_list(self, ctx, count, newest):
        if not await self.ensure_members(ctx):
            return
        count = min(max(count, 1), 20)
        members = sorted((m for m in ctx.guild.members if m.joined_at), key=lambda m: m.joined_at, reverse=newest)[:count]
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(m.display_name)}** · '
                 f'<t:{int(m.joined_at.timestamp())}:D> · <t:{int(m.joined_at.timestamp())}:R>'
                 for i, m in enumerate(members, 1)]
        await display(ctx, 'Newest members' if newest else 'Oldest members',
                      f'{len(members)} members\n' + ('\n'.join(lines) or 'No members found.'))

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
        lines = [f'`{i:02}` **{discord.utils.escape_markdown(m.display_name)}** · `{m.id}`\n'
                 f'-# {discord.utils.escape_markdown(m.top_role.name)}' for i, m in enumerate(members, 1)]
        await ctx.send(view=ResultsView(ctx, 'Server staff', f'{len(members)} members', lines),
                       allowed_mentions=discord.AllowedMentions.none())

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
        lines = [f'`{index:02}` **{discord.utils.escape_mentions(discord.utils.escape_markdown(e.user.name))}** · `{e.user.id}` · '
                 f'{discord.utils.escape_mentions(discord.utils.escape_markdown(e.reason or "No reason"))[:200]}'
                 for index, e in enumerate(entries, 1)]
        count = f'{len(entries)} bans' if len(entries) < 20 else 'Showing up to 20 bans'
        title = f'Bans in {discord.utils.escape_mentions(discord.utils.escape_markdown(ctx.guild.name))}'
        await ctx.send(view=ResultsView(ctx, title, count, lines, per_page=10, permission='ban_members'),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='guild')
    @commands.guild_only()
    async def guild(self, ctx):
        """Show additional server details."""
        guild = ctx.guild
        vanity = f'discord.gg/{guild.vanity_url_code}' if guild.vanity_url_code else 'None'
        features = ', '.join(guild.features[:5]) or 'None'
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(guild.name))
        parts = [ui.TextDisplay(f'## {name}')]
        if guild.icon:
            parts.extend((ui.MediaGallery(discord.MediaGalleryItem(media=str(guild.icon.url))), sep()))
        parts.append(ui.TextDisplay(
            f'**Server ID** `{guild.id}`\n**Vanity** {vanity}\n**Features** {features}\n'
            f'**NSFW level** {guild.nsfw_level}\n**Locale** {guild.preferred_locale}\n'
            f'**Partnered** {"Yes" if "PARTNERED" in guild.features else "No"} · '
            f'**Verified** {"Yes" if "VERIFIED" in guild.features else "No"}'))
        await ctx.send(view=box(*parts), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='guildstats')
    @commands.guild_only()
    async def guildstats(self, ctx):
        """Show member and channel counts."""
        if not await self.ensure_members(ctx):
            return
        bots = sum(m.bot for m in ctx.guild.members)
        total = ctx.guild.member_count or len(ctx.guild.members)
        online = sum(m.status != discord.Status.offline for m in ctx.guild.members) if self.bot.intents.presences else None
        await display(ctx, 'Server statistics', f'👥 **Members** `{total:,}`\n'
                      f'**Humans** `{total-bots:,}` · **Bots** `{bots:,}`\n'
                      f'**Online** `{online if online is not None else "Unavailable"}`\n'
                      f'**Text channels** `{len(ctx.guild.text_channels)}` · **Voice channels** `{len(ctx.guild.voice_channels)}`')


async def setup(bot):
    await bot.add_cog(ExtraInfo(bot))
