import os
import ast
import time
import socket
import ssl
import asyncio
import ipaddress
import operator
import datetime
import platform
import aiohttp
import discord
from discord import ui
from discord.ext import commands
from cogs.help import show_usage, COMMUNITY_URL
from utils import db
from utils import emojis as E
from utils.ui import success, error, box, neutral_box, sep, link_row, info_view, SUPPORT_URL, INVITE_URL, VOTE_URL, WHITE, ACCENT
from utils.components import TextModal, panel, Owned
from utils.pagination import ResultsView

DEFAULT_PREFIX = (os.getenv("DEFAULT_PREFIX") or ",")
SOURCE_URL = os.getenv("SOURCE_URL", SUPPORT_URL)
REPORT_CHANNEL_ID = int(os.getenv("REPORT_CHANNEL_ID") or 0)
ABUSEIPDB_KEY = os.getenv("ABUSEIPDB_KEY", "")
fmt = discord.utils.format_dt


def readable_enum(value):
    return str(getattr(value, 'name', value)).replace('_', ' ').title()


# ---------- safe math ----------
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.Pow: operator.pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv, ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str):
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            l, r = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(r) > 100:
                raise ValueError("Exponent too big")
            return OPS[type(n.op)](l, r)
        if isinstance(n, ast.UnaryOp) and type(n.op) in OPS:
            return OPS[type(n.op)](ev(n.operand))
        raise ValueError("Invalid expression")
    return ev(ast.parse(expr.replace("^", "**").replace("x", "*").replace("×", "*").replace("÷", "/"), mode="eval").body)


def info_embed(title, thumb=None):
    e = discord.Embed(color=WHITE, title=title)
    if thumb:
        e.set_thumbnail(url=thumb)
    return e


def _mem_mib():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except Exception:
        return 0.0


class AboutView(Owned):
    """About, Instances and Credits pages."""
    def __init__(self, cog, ctx):
        super().__init__(ctx)
        self.cog, self.bot = cog, ctx.bot

    def build(self, page):
        bot = self.bot
        users = sum(g.member_count or 0 for g in bot.guilds)
        secs = int(time.time() - self.cog.started)
        h, m = divmod(secs // 60, 60)
        up = f"{h // 24}d {h % 24}h {m}m" if h >= 24 else f"{h}h {m}m"
        mem = _mem_mib()
        sel = ui.Select(placeholder=page.capitalize(), options=[
            discord.SelectOption(label=l, value=l.lower(), default=l.lower() == page) for l in ("About", "Instances", "Credits")])

        async def pick(i):
            await i.response.edit_message(view=self.build(sel.values[0]))
        sel.callback = self.guard(pick)

        parts = []
        if page == "about":
            count = sum(1 for _ in bot.walk_commands())
            parts.append(ui.Section(ui.TextDisplay(
                f"## {discord.utils.escape_markdown(bot.user.name)}\nDeveloped and maintained by [l]({COMMUNITY_URL})\n"
                f"-# `{count:,}` registered commands"), accessory=ui.Thumbnail(media=bot.user.display_avatar.url)))
            parts += [sep(), ui.TextDisplay(
                f"### Bot\n{E.UI_INFO_USERS} **Members across servers** `{users:,}`\n{E.UI_INFO_SERVERS} **Servers** `{len(bot.guilds):,}`\n"
                f"{E.UI_INFO_CREATED} **Created** <t:{int(bot.user.created_at.timestamp())}:R>\n\n"
                f"### System\n{E.UI_INFO_LATENCY} **Latency** `{round(bot.latency * 1000)}ms`\n"
                f"{E.UI_INFO_LAUNCHED} **Launched** <t:{int(self.cog.started)}:R> (`{up}`)"),
                sep(), ui.TextDisplay(f"-# discord.py `{discord.__version__}` · Python `{platform.python_version()}`")]
        elif page == "instances":
            parts.append(ui.TextDisplay(f"**1 instance · {mem:,.2f} MiB total**\n"
                                        f"> **Instance 1** · shard 0\n> Servers `{len(bot.guilds):,}` · Users `{users:,}` · Memory\n"
                                        f"> `{mem:,.2f} MiB` · Ping `{round(bot.latency * 1000)}ms` · updated `1` seconds ago"))
        else:
            parts += [sep(), ui.TextDisplay(f"**Team Members**\n• **Developer:** [l]({COMMUNITY_URL})")]
        parts += [sep(), ui.ActionRow(sel), link_row(("Invite Me", INVITE_URL, None), ("Support", SUPPORT_URL, None))]
        v = ui.LayoutView(timeout=300)
        v.add_item(ui.Container(*parts, accent_colour=ACCENT))
        return v


def bot_info_view(cog, bot):
    """Present live Liability metrics in the compact bot information card."""
    count = sum(1 for _ in bot.walk_commands())
    members = sum(guild.member_count or 0 for guild in bot.guilds)
    shards = getattr(bot, 'shard_count', None) or 1
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(bot.user.name))
    header = (f'## {name}\nDeveloped and maintained by [l]({COMMUNITY_URL})\n'
              f'-# `{count:,}` commands across `{shards:,}` {"shard" if shards == 1 else "shards"}')
    fields = (f'### Bot\n{E.UI_INFO_USERS} **Users** `{members:,}`\n'
              f'{E.UI_INFO_SERVERS} **Servers** `{len(bot.guilds):,}`\n'
              f'{E.UI_INFO_CREATED} **Created** <t:{int(bot.user.created_at.timestamp())}:R>\n'
              f'### System\n{E.UI_INFO_LATENCY} **Latency** `{round(bot.latency * 1000)}ms`\n'
              f'{E.UI_INFO_LAUNCHED} **Launched** <t:{int(cog.started)}:R>\n'
              f'{E.UI_INFO_CLUSTERS} **Clusters** Unavailable\n'
              f'{E.UI_INFO_RESTARTED} **Restarted** <t:{int(cog.started)}:R>')
    footer = (f'-# discord.py v{discord.__version__} · Python v{platform.python_version()}\n'
              '-# Users are counted per server; members in multiple servers are counted more than once.')
    support = COMMUNITY_URL if SUPPORT_URL.rstrip('/') == 'https://discord.com' else SUPPORT_URL
    website = os.getenv('WEBSITE_URL', '').strip() or (SOURCE_URL if SOURCE_URL != SUPPORT_URL else '')
    buttons = [ui.Button(label='Support', emoji=E.UI_INFO_SUPPORT, url=support, style=discord.ButtonStyle.link)]
    buttons.append(ui.Button(label='Website', emoji=E.UI_INFO_WEBSITE, url=website, style=discord.ButtonStyle.link)
                   if website else ui.Button(label='Website', emoji=E.UI_INFO_WEBSITE,
                                             style=discord.ButtonStyle.secondary, disabled=True))
    return box(ui.Section(ui.TextDisplay(header), accessory=ui.Thumbnail(media=bot.user.display_avatar.url)),
               sep(), ui.TextDisplay(fields), sep(), ui.TextDisplay(footer), ui.ActionRow(*buttons))


class UserCard(ui.LayoutView):
    """User information and image pages with private navigation."""
    def __init__(self, ctx, bot, user, page='info', *, banner_url=None, expanded=()):
        super().__init__(timeout=600)
        self.ctx, self.bot, self.user = ctx, bot, user
        self.page, self.banner_url, self.expanded = page, banner_url, set(expanded)
        self.add_item(self._container())

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    def _section(self, label, summary, body):
        opened = label in self.expanded
        control = ui.Button(emoji=E.UI_COLLAPSE if opened else E.UI_EXPAND, style=discord.ButtonStyle.secondary)

        async def toggle(interaction):
            expanded = set(self.expanded)
            expanded.symmetric_difference_update({label})
            await interaction.response.edit_message(view=UserCard(self.ctx, self.bot, self.user,
                                                                    expanded=expanded),
                                                    allowed_mentions=discord.AllowedMentions.none())
        control.callback = toggle
        text = f'**{label}**\n-# {summary}' + (f'\n{body}' if opened else '')
        return ui.Section(ui.TextDisplay(text[:3500]), accessory=control)

    def _button(self, label, page):
        icon = {'Avatar': E.UI_AVATAR, 'Banner': E.UI_BANNER, 'User info': E.UI_USER}[label]
        control = ui.Button(label=label, emoji=icon, style=discord.ButtonStyle.secondary)

        async def navigate(interaction):
            await interaction.response.defer(ephemeral=True, thinking=True)
            banner_url = None
            if page == 'banner':
                try:
                    user = await self.bot.fetch_user(self.user.id)
                    banner_url = str(user.banner.with_size(1024).url) if user.banner else None
                except discord.HTTPException:
                    return await interaction.edit_original_response(view=error('Could not load the banner.'))
            await interaction.edit_original_response(view=UserCard(self.ctx, self.bot, self.user, page, banner_url=banner_url),
                                                     allowed_mentions=discord.AllowedMentions.none())
        control.callback = navigate
        return control

    def _container(self):
        user = self.user
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(user.display_name))[:150]
        avatar = str(user.display_avatar.with_size(1024).url)
        if self.page != 'info':
            image_url = avatar if self.page == 'avatar' else self.banner_url
            title = 'Avatar' if self.page == 'avatar' else 'Banner'
            if image_url:
                children = [ui.TextDisplay(f'# {name}\'s {title}'),
                            ui.MediaGallery(discord.MediaGalleryItem(media=image_url)), sep()]
            else:
                mention = getattr(self.ctx.author, 'mention', '')
                lead = f'{mention} · ' if mention else ''
                children = [ui.TextDisplay(f'{E.UI_WARNING} {lead}{name} does not have a banner'), sep()]
            controls = []
            if self.page != 'avatar':
                controls.append(self._button('Avatar', 'avatar'))
            if self.page != 'banner':
                controls.append(self._button('Banner', 'banner'))
            controls.append(self._button('User info', 'info'))
            if image_url:
                controls.append(ui.Button(label='Download', url=image_url, style=discord.ButtonStyle.link))
            children.append(ui.ActionRow(*controls))
            return ui.Container(*children, accent_colour=ACCENT)

        created = f'{fmt(user.created_at, "D")} — {fmt(user.created_at, "R")}'
        username = discord.utils.escape_mentions(discord.utils.escape_markdown(getattr(user, 'name', str(user))))
        text = f'# {name}\n[{name} (@{username})](https://discord.com/users/{user.id})\n**Created** {created}'
        member = user if isinstance(user, discord.Member) else None
        if member and member.joined_at:
            text += f'\n**Joined** {fmt(member.joined_at, "D")} — {fmt(member.joined_at, "R")}'
        roles = list(reversed(member.roles[1:])) if member else []
        role_text = ' '.join(role.mention for role in roles[:40]) or 'None'
        about = f"**Bot:** {'Yes' if user.bot else 'No'}"
        if member:
            key = [p.replace('_', ' ').title() for p, enabled in member.guild_permissions
                   if enabled and p in ('administrator', 'manage_guild', 'ban_members', 'kick_members', 'manage_roles', 'manage_channels')]
            if key:
                about += '\n**Key Permissions:** ' + ', '.join(key)
            if member.premium_since:
                about += f'\n**Boosting Since:** {fmt(member.premium_since, "R")}'
        children = [ui.Section(ui.TextDisplay(text), accessory=ui.Thumbnail(media=avatar)), sep(),
                    self._section('Roles', f'{len(roles)} roles', role_text), sep(),
                    self._section('About', 'More about this user', about), sep(),
                    self._section('Assets', 'Full-size images', 'Use the buttons below to view the avatar or banner.')]
        if 'Assets' in self.expanded:
            children.append(ui.ActionRow(self._button('Avatar', 'avatar'), self._button('Banner', 'banner')))
        children.extend((sep(), ui.TextDisplay(f'-# ID `{user.id}`'),
                         ui.ActionRow(ui.Button(label='Profile', emoji=E.UI_AVATAR,
                                                url=f'https://discord.com/users/{user.id}', style=discord.ButtonStyle.link))))
        return ui.Container(*children, accent_colour=ACCENT)


class ServerInfoView(ui.LayoutView):
    """Server overview with expandable, read-only details."""
    def __init__(self, ctx, bot, expanded=()):
        super().__init__(timeout=600)
        self.ctx, self.bot, self.guild = ctx, bot, ctx.guild
        self.expanded = set(expanded)
        self.add_item(self._container())

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id or interaction.guild_id != self.guild.id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    def _section(self, label, summary, details):
        opened = label in self.expanded
        control = ui.Button(emoji=E.UI_COLLAPSE if opened else E.UI_EXPAND, style=discord.ButtonStyle.secondary)

        async def toggle(interaction):
            expanded = self.expanded ^ {label}
            await interaction.response.edit_message(view=ServerInfoView(self.ctx, self.bot, expanded),
                                                    allowed_mentions=discord.AllowedMentions.none())

        control.callback = toggle
        text = f'**{label}**\n-# {summary}' + (f'\n{details}' if opened else '')
        return ui.Section(ui.TextDisplay(text[:3500]), accessory=control)

    async def more(self, interaction):
        guild = self.guild
        parts = [ui.TextDisplay(f'### Server assets\n**ID** `{guild.id}`\n'
                                f'**Created** {fmt(guild.created_at, "F")}')]
        links = []
        if guild.icon:
            links.append(ui.Button(label='Icon', url=str(guild.icon.url), style=discord.ButtonStyle.link))
        if guild.banner:
            links.append(ui.Button(label='Banner', url=str(guild.banner.url), style=discord.ButtonStyle.link))
        if links:
            parts.append(ui.ActionRow(*links))
        else:
            parts.append(ui.TextDisplay('-# No server icon or banner is available.'))
        await interaction.response.send_message(view=neutral_box(*parts), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    def _container(self):
        guild = self.guild
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(guild.name))
        description = discord.utils.escape_mentions(guild.description or '')[:1000]
        header = (f'## {name}\n-# Owned by <@{guild.owner_id}> · '
                  f'Created {fmt(guild.created_at, "D")}, {fmt(guild.created_at, "R")}')
        if description:
            header += f'\n{description}'
        first = ui.TextDisplay(header)
        if guild.icon:
            first = ui.Section(first, accessory=ui.Thumbnail(media=str(guild.icon.url)))

        total = f'{guild.member_count:,}' if guild.member_count is not None else 'Unknown'
        presence = getattr(guild, 'approximate_presence_count', None)
        intents = getattr(self.bot, 'intents', None)
        if presence is None and getattr(intents, 'presences', False) and guild.chunked:
            presence = sum(member.status != discord.Status.offline for member in guild.members)
        online = f'🟢 {presence:,} online · ' if presence is not None else ''
        bots = sum(member.bot for member in guild.members)
        bot_label = 'bots' if guild.chunked else 'cached bots'
        count_text = (f'{online}**{total}** members · {bots:,} {bot_label}\n'
                      f'**{len(guild.channels)}** channels · **{len(guild.roles)}** roles · '
                      f'**{len(guild.emojis)}** emojis · **{len(guild.stickers)}** stickers')

        channel_summary = f'{len(guild.text_channels)} text, {len(guild.voice_channels)} voice, {len(guild.categories)} categories'
        channel_details = (f'**Text** `{len(guild.text_channels)}` · **Voice** `{len(guild.voice_channels)}`\n'
                           f'**Categories** `{len(guild.categories)}` · **All channels** `{len(guild.channels)}`')
        boost_summary = f'Level {guild.premium_tier} with {guild.premium_subscription_count or 0} boosts'
        boost_details = (f'**Emoji slots** `{guild.emoji_limit}` · **Sticker slots** `{guild.sticker_limit}`\n'
                         f'**Upload limit** `{guild.filesize_limit // (1024 * 1024)}` MiB')
        security_summary = f'{readable_enum(guild.verification_level)} verification'
        security_details = (f'**Content filter** {readable_enum(guild.explicit_content_filter)}\n'
                            f'**MFA level** {readable_enum(guild.mfa_level)}\n'
                            f'**Notifications** {readable_enum(guild.default_notifications)}')
        features = sorted(discord.utils.escape_mentions(discord.utils.escape_markdown(feature.replace('_', ' ').title()))
                          for feature in guild.features)
        lines = []
        for feature in features:
            if len('\n'.join(lines)) + len(feature) + 3 > 1200:
                break
            lines.append(f'• {feature}')
        feature_details = '\n'.join(lines) or 'No features enabled.'
        if len(features) > len(lines):
            feature_details += f'\n-# {len(features) - len(lines)} more features.'
        more = ui.Button(label='•••', style=discord.ButtonStyle.secondary)
        more.callback = self.more
        children = [first, sep(), ui.TextDisplay(count_text), sep(),
                    self._section('Channels', channel_summary, channel_details), sep(),
                    self._section('Boosts', boost_summary, boost_details), sep(),
                    self._section('Security', security_summary, security_details), sep(),
                    self._section('Features', f'{len(features)} turned on', feature_details), sep(),
                    ui.TextDisplay(f'-# ID `{guild.id}` · {guild.preferred_locale}'), ui.ActionRow(more)]
        if guild.banner:
            children.extend((sep(), ui.MediaGallery(discord.MediaGalleryItem(media=str(guild.banner.url)))))
        return ui.Container(*children, accent_colour=ACCENT)


class ChannelInfoView(ui.LayoutView):
    """Channel and voice information with owned details controls."""
    def __init__(self, ctx, channel, *, voice=False, expanded=()):
        super().__init__(timeout=600)
        self.ctx, self.channel, self.voice = ctx, channel, voice
        self.expanded = set(expanded)
        self.add_item(self._container())

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id or interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    def _section(self, label, summary, details):
        opened = label in self.expanded
        control = ui.Button(emoji=E.UI_COLLAPSE if opened else E.UI_EXPAND, style=discord.ButtonStyle.secondary)

        async def toggle(interaction):
            expanded = self.expanded ^ {label}
            await interaction.response.edit_message(
                view=ChannelInfoView(self.ctx, self.channel, voice=self.voice, expanded=expanded),
                allowed_mentions=discord.AllowedMentions.none())

        control.callback = toggle
        text = f'**{label}**\n-# {summary}' + (f'\n{details}' if opened else '')
        return ui.Section(ui.TextDisplay(text[:3500]), accessory=control)

    def _container(self):
        channel = self.channel
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(channel.name))
        category = discord.utils.escape_mentions(discord.utils.escape_markdown(channel.category.name)) if channel.category else 'None'
        kind = readable_enum(channel.type)
        heading = (f'## {"" if self.voice else "#"}{name}\n-# {kind} · '
                   f'Created {fmt(channel.created_at, "D")}, {fmt(channel.created_at, "R")}')
        details = f'**Category** {category}\n**Position** `{channel.position}`\n**ID** `{channel.id}`'
        settings = 'No additional settings.'
        summary = kind
        if isinstance(channel, discord.TextChannel):
            summary = f'Slowmode {channel.slowmode_delay}s · {"age-restricted" if channel.is_nsfw() else "not age-restricted"}'
            heading = (f'### <#{channel.id}> **{kind} channel** in `{category}`\n'
                       f'**Created** {fmt(channel.created_at, "D")} — {fmt(channel.created_at, "R")}\n'
                       f'**Slowmode** `{channel.slowmode_delay or "off"}` · '
                       f'**Age restricted** `{"yes" if channel.is_nsfw() else "no"}`')
            topic = discord.utils.escape_mentions(channel.topic or 'No topic')[:1024]
            settings = f'**Slowmode** `{channel.slowmode_delay}s`\n**Age-restricted** {"Yes" if channel.is_nsfw() else "No"}\n**Topic** {topic}'
        if self.voice:
            summary = f'{len(channel.members)}/{channel.user_limit or "∞"} connected'
            members = ', '.join(member.mention for member in channel.members[:25]) or 'None'
            settings = (f'**Members** `{len(channel.members)}/{channel.user_limit or "∞"}`\n'
                        f'**Bitrate** `{channel.bitrate // 1000}` kbps\n'
                        f'**Region** {channel.rtc_region or "Automatic"}\n**Connected** {members}')
            if len(channel.members) > 25:
                settings += f'\n-# Showing 25 of {len(channel.members)} members.'
        perms = channel.permissions_for(self.ctx.author)
        access = (f'**View channel** {"Yes" if perms.view_channel else "No"}\n'
                  f'**Send messages** {"Yes" if perms.send_messages else "No"}\n'
                  f'**Connect to voice** {"Yes" if perms.connect else "No"}')
        children = [ui.TextDisplay(heading), sep(), self._section('Details', f'#{name} · Category · {category}', details), sep(),
                    self._section('Settings' if not self.voice else 'Voice', summary, settings), sep(),
                    self._section('Your access', 'Your effective channel permissions', access), sep(),
                    ui.TextDisplay(f'-# ID `{channel.id}`')]
        return ui.Container(*children, accent_colour=ACCENT)


class Utility(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.started = time.time()
        self.session: aiohttp.ClientSession | None = None
        self.seen_cache = {}

    async def cog_load(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS lastseen (guild_id INTEGER, user_id INTEGER, ts INTEGER, channel_id INTEGER, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS profiles (user_id INTEGER PRIMARY KEY, bio TEXT, color TEXT);
        """)
        await db.conn.commit()

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    async def get_json(self, url, **kw):
        async with self.session.get(url, **kw) as r:
            if r.status >= 400:
                return None
            return await r.json(content_type=None)

    # ================= SERVER & MEMBER INFO =================
    @commands.command(name="serverinfo", aliases=["si", "guildinfo"], extras={"perm": "None"})
    @commands.guild_only()
    async def serverinfo(self, ctx):
        """View information about this server."""
        await ctx.send(view=ServerInfoView(ctx, self.bot), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="userinfo", aliases=["ui", "whois", "memberinfo", "mi"], extras={"perm": "None", "usage": "userinfo [@user]"})
    async def userinfo(self, ctx, user: discord.Member | discord.User = None):
        """View information about a user."""
        user = user or ctx.author
        await ctx.send(view=UserCard(ctx, self.bot, user), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="channelinfo", aliases=["ci"], extras={"perm": "None", "usage": "channelinfo [#channel]"})
    @commands.guild_only()
    async def channelinfo(self, ctx, channel: discord.abc.GuildChannel = None):
        """View information about a channel."""
        ch = channel or ctx.channel
        await ctx.send(view=ChannelInfoView(ctx, ch), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="vcinfo", extras={"perm": "None", "usage": "vcinfo [voice channel]"})
    @commands.guild_only()
    async def vcinfo(self, ctx, channel: discord.VoiceChannel = None):
        """View information about a voice channel."""
        ch = channel or (ctx.author.voice.channel if ctx.author.voice else None)
        if not ch:
            return await show_usage(ctx)
        await ctx.send(view=ChannelInfoView(ctx, ch, voice=True), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="accountage", extras={"perm": "None", "usage": "accountage [@user]"})
    async def accountage(self, ctx, user: discord.User = None):
        """Check how old an account is."""
        user = user or ctx.author
        days = (discord.utils.utcnow() - user.created_at).days
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(user.name))
        await ctx.send(view=neutral_box(ui.TextDisplay(
            f"### Account age · {name}\n**Created** {fmt(user.created_at, 'F')}\n"
            f"**Age** {fmt(user.created_at, 'R')} · `{days:,}` days\n-# User ID · `{user.id}`")),
            allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="lastseen", extras={"perm": "None", "usage": "lastseen [@user]"})
    @commands.guild_only()
    async def lastseen(self, ctx, user: discord.Member = None):
        """See when a member last sent a message here."""
        user = user or ctx.author
        r = await db.fetchone("SELECT ts, channel_id FROM lastseen WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        if not r:
            return await ctx.send(view=error(f"I haven't seen **{user.name}** chat yet."))
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(user.name))
        await ctx.send(view=neutral_box(ui.TextDisplay(f"### Last seen · {name}\n"
            f"**Last message** <t:{r[0]}:R> · <t:{r[0]}:F>\n**Channel** <#{r[1]}>")),
            allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot:
            return
        key, now = (m.guild.id, m.author.id), int(time.time())
        if now - self.seen_cache.get(key, 0) < 60:  # har message pe DB write nahi
            return
        self.seen_cache[key] = now
        await db.execute("INSERT OR REPLACE INTO lastseen VALUES (?, ?, ?, ?)", m.guild.id, m.author.id, now, m.channel.id)

    @commands.command(name="membercount", aliases=["mc"], extras={"perm": "None"})
    @commands.guild_only()
    async def membercount(self, ctx):
        """Show the server member count."""
        g = ctx.guild
        title = discord.utils.escape_mentions(discord.utils.escape_markdown(g.name))
        if not getattr(g, 'chunked', False) and callable(getattr(g, 'chunk', None)):
            try:
                await asyncio.wait_for(g.chunk(cache=True), timeout=8)
            except (discord.DiscordException, asyncio.TimeoutError, OSError):
                pass
        complete = getattr(g, 'chunked', False)
        bots = sum(member.bot for member in g.members)
        total = g.member_count
        client = getattr(ctx, 'bot', self.bot)
        intents = getattr(client, 'intents', None)
        approximate = False
        if complete and getattr(intents, 'presences', False):
            online = sum(member.status != discord.Status.offline for member in g.members)
        else:
            online = getattr(g, 'approximate_presence_count', None)
            if online is None and callable(getattr(client, 'fetch_guild', None)):
                try:
                    fetched = await asyncio.wait_for(client.fetch_guild(g.id, with_counts=True), timeout=8)
                    online = fetched.approximate_presence_count
                    if total is None:
                        total = fetched.approximate_member_count
                except (discord.DiscordException, asyncio.TimeoutError, OSError):
                    pass
            approximate = online is not None
        if not isinstance(online, int) or isinstance(online, bool) or online < 0 or (total is not None and online > total):
            online = None
        offline = total - online if total is not None and online is not None else None
        total_text = f'{total:,}' if total is not None else 'Unknown'
        online_text = f'{online:,}' if online is not None else 'Unavailable'
        offline_text = f'{offline:,}' if offline is not None else 'Unavailable'
        breakdown = (f'{E.UI_ONLINE} {online_text} online  {E.UI_MEMBERS} {offline_text} offline  '
                     f'{E.UI_BOTS} {bots:,} {"bots" if complete else "cached bots"}')
        if approximate and online is not None:
            breakdown += '\n-# Online and offline counts are approximate.'
        if not complete:
            breakdown += '\n-# Member cache is incomplete.'
        content = f'# {total_text}\n-# members in **{title}**'
        icon = getattr(g, 'icon', None)
        body = ui.Section(ui.TextDisplay(content), accessory=ui.Thumbnail(media=str(icon.url))) if icon else ui.TextDisplay(content)
        await ctx.send(view=box(body, sep(), ui.TextDisplay(breakdown)),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="boostcount", aliases=["boosts"], extras={"perm": "None"})
    @commands.guild_only()
    async def boostcount(self, ctx):
        """Show the server boost count."""
        g = ctx.guild
        title = discord.utils.escape_mentions(discord.utils.escape_markdown(g.name))
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Boosts in {title}\n'
            f'🚀 **Boosts** `{g.premium_subscription_count}`\n⭐ **Level** `{g.premium_tier}`\n'
            f'👥 **Cached boosters** `{len(g.premium_subscribers)}`')),
            allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="permissions", aliases=["perms"], extras={"perm": "None", "usage": "permissions [@user]"})
    @commands.guild_only()
    async def permissions(self, ctx, user: discord.Member = None):
        """List a member's permissions."""
        user = user or ctx.author
        perms = [p.replace("_", " ").title() for p, v in user.guild_permissions if v]
        title = f'Permissions for {discord.utils.escape_mentions(discord.utils.escape_markdown(user.name))}'
        lines = [f'`{index:02}` {permission}' for index, permission in enumerate(perms, 1)]
        await ctx.send(view=ResultsView(ctx, title, f'{len(perms)} server permissions', lines, per_page=10),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="audit", extras={"perm": "View Audit Log", "usage": "audit [amount]"})
    @commands.guild_only()
    @commands.has_permissions(view_audit_log=True)
    @commands.bot_has_permissions(view_audit_log=True)
    async def audit(self, ctx, amount: int = 20):
        """Show recent audit log entries."""
        lines = []
        try:
            async for en in ctx.guild.audit_logs(limit=max(1, min(amount, 25))):
                action = str(en.action).split(".")[-1].replace("_", " ").title()
                target_id = getattr(en.target, 'id', None)
                actor = en.user.mention if en.user else 'Unknown'
                lines.append(f'`{len(lines) + 1}` {action} '+
                             (f'`{target_id}`' if target_id else 'N/A') +
                             f'\n-# <t:{int(en.created_at.timestamp())}:R> by {actor}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not load the audit log.'))
        title = f'Audit log for @ {discord.utils.escape_mentions(discord.utils.escape_markdown(ctx.guild.name))}'
        icon = getattr(ctx.guild, 'icon', None)
        entries = f'{len(lines)} entr{"y" if len(lines) == 1 else "ies"}'
        await ctx.send(view=ResultsView(ctx, title, entries, lines, per_page=5, permission='view_audit_log',
                                        header=f'-# {title}\n### {entries}',
                                        thumbnail=str(icon.url) if icon else None),
                       allowed_mentions=discord.AllowedMentions.none())

    # ================= PROFILES & AVATARS =================
    @commands.command(name="avatar", aliases=["av", "pfp", "icon"], extras={"perm": "None", "usage": "avatar [@user]"})
    async def avatar(self, ctx, user: discord.Member | discord.User = None):
        """Show a user's avatar."""
        user = user or ctx.author
        await ctx.send(view=UserCard(ctx, self.bot, user, page='avatar'),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="banner", extras={"perm": "None", "usage": "banner [@user]"})
    async def banner(self, ctx, user: discord.User = None):
        """Show a user's banner."""
        user = await self.bot.fetch_user((user or ctx.author).id)
        if not user.banner:
            return await ctx.send(view=UserCard(ctx, self.bot, user, page='banner'),
                                  allowed_mentions=discord.AllowedMentions.none())
        await ctx.send(view=UserCard(ctx, self.bot, user, page='banner', banner_url=str(user.banner.with_size(1024).url)),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="guildbanner", aliases=["serverbanner"], extras={"perm": "None"})
    @commands.guild_only()
    async def guildbanner(self, ctx):
        """Show this server's banner."""
        if not ctx.guild.banner:
            return await ctx.send(view=error("This server has no banner."))
        await self._image(ctx, f"{ctx.guild.name}'s Banner", ctx.guild.banner.with_size(1024).url)

    async def _image(self, ctx, title, url):
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"# {title}"), ui.MediaGallery(discord.MediaGalleryItem(media=url)),
                                sep(), ui.ActionRow(ui.Button(label='Download', url=str(url), style=discord.ButtonStyle.link)),
                                accent_colour=ACCENT))
        await ctx.send(view=v)

    @commands.group(name="get", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def get(self, ctx):
        """Get a user's pfp or banner."""
        await ctx.invoke(self.bot.get_command("help"), command="get")

    @get.command(name="pfp", extras={"usage": "get pfp [@user]"})
    async def get_pfp(self, ctx, user: discord.Member | discord.User = None):
        """Get a user's profile picture."""
        await self.avatar(ctx, user)

    @get.command(name="banner", extras={"usage": "get banner [@user]"})
    async def get_banner(self, ctx, user: discord.User = None):
        """Get a user's banner."""
        await self.banner(ctx, user)

    @get.command(name="wallpaper", aliases=["wp"], extras={"usage": "get wallpaper [query]"})
    async def get_wallpaper(self, ctx, *, query: str = ""):
        """Get a random HD wallpaper."""
        d = await self.get_json("https://wallhaven.cc/api/v1/search", params={"q": query, "sorting": "random", "categories": "110", "purity": "100"})
        items = (d or {}).get("data") or []
        if not items:
            return await ctx.send(view=error("No wallpapers found."))
        await self._image(ctx, f"Wallpaper{' — ' + query if query else ''}", items[0]["path"])

    @commands.command(name="profile", extras={"perm": "None", "usage": "profile [@user]"})
    async def profile(self, ctx, user: discord.Member | discord.User = None):
        """Show a profile card."""
        user = user or ctx.author
        r = await db.fetchone("SELECT bio, color FROM profiles WHERE user_id=?", user.id)
        bio, color = (r or (None, None))
        try:
            col = int((color or "FFFFFF").lstrip("#"), 16)
        except ValueError:
            col = WHITE
        e = discord.Embed(color=col, title=user.display_name, description=bio or "*No bio set. Use `profileedit` to add one.*")
        e.set_thumbnail(url=user.display_avatar.url)
        e.add_field(name="Username", value=user.name)
        e.add_field(name="Created", value=fmt(user.created_at, "R"))
        if isinstance(user, discord.Member) and user.joined_at:
            e.add_field(name="Joined", value=fmt(user.joined_at, "R"))
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="profileedit", extras={"perm": "None"})
    async def profileedit(self, ctx):
        """Edit your profile card bio and colour."""
        r = await db.fetchone("SELECT bio, color FROM profiles WHERE user_id=?", ctx.author.id) or (None, None)

        async def done(i, vals):
            await db.execute("INSERT OR REPLACE INTO profiles VALUES (?, ?, ?)", ctx.author.id, vals[0] or None, vals[1] or None)
            await i.response.send_message(view=success("Your profile has been updated."), ephemeral=True)

        async def open_modal(i):
            if i.user.id != ctx.author.id:
                return await i.response.send_message("This button isn't for you.", ephemeral=True)
            await i.response.send_modal(TextModal("Edit Profile", [("Bio", r[0], True, False), ("Colour (hex)", r[1], False, False)], done))

        b = ui.Button(label="Edit Profile", style=discord.ButtonStyle.primary)
        b.callback = open_modal
        row = ui.ActionRow()
        row.add_item(b)
        await ctx.send(view=panel(ui.TextDisplay("### Profile Editor\nClick below to edit your bio and colour."), row))

    # ================= BOT INFO & SUPPORT =================
    @commands.command(name="support", extras={"perm": "None"})
    async def support(self, ctx):
        """Get the support server link."""
        await ctx.send(view=box(ui.TextDisplay("Need help? Join my support server."), link_row(("Support", SUPPORT_URL, None))))

    @commands.command(name="invite", aliases=["invitebot"], extras={"perm": "None"})
    async def invite(self, ctx):
        """Get the bot invite link."""
        name = self.bot.user.name
        invite = INVITE_URL
        if invite.rstrip("/") == "https://discord.com":  # .env mein INVITE_URL na ho to bot ID se link banao
            invite = f"https://discord.com/oauth2/authorize?client_id={self.bot.user.id}&permissions=8&scope=bot"
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(name))
        body = ui.Section(ui.TextDisplay(f'**{name}**\n> Invite **{name}** to your server'),
                          accessory=ui.Thumbnail(media=str(self.bot.user.display_avatar.url)))
        await ctx.send(view=box(body, link_row(("Invite", invite, None))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="vote", extras={"perm": "None"})
    async def vote(self, ctx):
        """Vote for the bot."""
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(self.bot.user.name))
        body = ui.Section(ui.TextDisplay(f'**{name}**\nVote for **{name}** on top.gg to support the bot!'),
                          accessory=ui.Thumbnail(media=str(self.bot.user.display_avatar.url)))
        await ctx.send(view=box(body, link_row(("Vote on top.gg", VOTE_URL, None))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="report", extras={"perm": "None", "usage": "report <issue>"})
    @commands.cooldown(1, 120, commands.BucketType.user)
    async def report(self, ctx, *, issue: str):
        """Report a bug or issue to the developers."""
        ch = self.bot.get_channel(REPORT_CHANNEL_ID) if REPORT_CHANNEL_ID else None
        if not ch:
            return await ctx.send(view=error("Reports are not set up. Please join the support server instead."))
        e = discord.Embed(color=WHITE, title="New Report", description=issue[:4000])
        e.set_author(name=f"{ctx.author} ({ctx.author.id})", icon_url=ctx.author.display_avatar.url)
        e.add_field(name="Server", value=f"{ctx.guild.name} (`{ctx.guild.id}`)" if ctx.guild else "DM")
        await ch.send(embed=e)
        await ctx.send(view=success("Your report has been sent. Thank you!"))

    @commands.command(name="users", extras={"perm": "None"})
    async def users(self, ctx):
        """Total users the bot can see."""
        members = sum(g.member_count or 0 for g in self.bot.guilds)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Community\n👥 **Members across servers** `{members:,}`\n'
            f'🗄️ **Servers** `{len(self.bot.guilds):,}`\n-# Members in multiple servers can be counted more than once.')))

    @commands.command(name="about", extras={"perm": "None"})
    async def about(self, ctx):
        """About the bot."""
        await ctx.send(view=AboutView(self, ctx).build("about"), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="botinfo", extras={"perm": "None"})
    async def botinfo(self, ctx):
        """Show the bot's information and links."""
        await ctx.send(view=bot_info_view(self, self.bot), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="uptime", extras={"perm": "None"})
    async def uptime(self, ctx):
        """How long the bot has been online."""
        secs = int(time.time() - self.started)
        d, r = divmod(secs, 86400); h, r = divmod(r, 3600); m, s = divmod(r, 60)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### Uptime\n🚀 **Online** `{d}d {h}h {m}m {s}s`\n'
            f'**Launched** <t:{int(self.started)}:F> · <t:{int(self.started)}:R>')))

    @commands.command(name="ping", extras={"perm": "None"})
    async def ping(self, ctx):
        """Check the bot latency."""
        t = time.perf_counter()
        await db.fetchone("SELECT 1")
        dbms = (time.perf_counter() - t) * 1000
        text = (f"ℹ️ {ctx.author.mention} · Latency: `{round(self.bot.latency * 1000)}ms`\n"
                f"-# WebSocket connected · database `{dbms:.1f}ms`")
        status_url = os.getenv('STATUS_URL')
        content = ui.Section(ui.TextDisplay(text), accessory=ui.Button(label='Status', url=status_url)) if status_url else ui.TextDisplay(text)
        await ctx.send(view=neutral_box(content), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="src", aliases=["source"], extras={"perm": "None"})
    async def src(self, ctx):
        """Get the bot's source / website link."""
        await ctx.send(view=box(ui.TextDisplay("Here you go!"), link_row(("Source", SOURCE_URL, None))))

    # ================= SERVER SETTINGS =================
    @commands.group(name="customize", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    @commands.guild_only()
    async def customize(self, ctx):
        """Customize how the bot looks in this server."""
        await ctx.invoke(self.bot.get_command("help"), command="customize")

    @customize.command(name="nick", extras={"perm": "Manage Server", "usage": "customize nick [name]"})
    @commands.has_permissions(manage_guild=True)
    async def customize_nick(self, ctx, *, name: str = None):
        """Change (or reset) my nickname in this server."""
        await ctx.guild.me.edit(nick=name)
        await ctx.send(view=success(f"My nickname is now **{name}**." if name else "My nickname has been reset."))

    # ================= GENERAL TOOLS =================
    @commands.command(name="embed", extras={"perm": "Manage Messages", "usage": "embed [#channel]"})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def embed(self, ctx, channel: discord.TextChannel = None):
        """Build and send a custom embed."""
        channel = channel or ctx.channel

        async def done(i, vals):
            title, desc, color, image, footer = vals
            try:
                col = int((color or "FFFFFF").lstrip("#"), 16)
            except ValueError:
                col = WHITE
            e = discord.Embed(title=title or None, description=desc or None, color=col)
            if image:
                e.set_image(url=image)
            if footer:
                e.set_footer(text=footer)
            try:
                await channel.send(embed=e)
            except discord.HTTPException as ex:
                return await i.response.send_message(view=error(f"Couldn't send: {ex.text}"), ephemeral=True)
            await i.response.send_message(view=success(f"Embed sent to {channel.mention}."), ephemeral=True)

        await self._modal_button(ctx, "Embed Builder", "Click below to build your embed.", TextModal(
            "Embed Builder", [("Title", None, False, False), ("Description", None, True, False), ("Colour (hex)", None, False, False),
                              ("Image URL", None, False, False), ("Footer", None, False, False)], done))

    @commands.command(name="container", extras={"perm": "Manage Messages", "usage": "container [#channel]"})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def container(self, ctx, channel: discord.TextChannel = None):
        """Build and send a components-v2 container message."""
        channel = channel or ctx.channel

        async def done(i, vals):
            text, image = vals
            v = ui.LayoutView(timeout=None)
            parts = [ui.TextDisplay(text)]
            if image:
                parts += [sep(), ui.MediaGallery(discord.MediaGalleryItem(media=image))]
            v.add_item(ui.Container(*parts, accent_colour=ACCENT))
            try:
                await channel.send(view=v)
            except discord.HTTPException as ex:
                return await i.response.send_message(view=error(f"Couldn't send: {ex.text}"), ephemeral=True)
            await i.response.send_message(view=success(f"Container sent to {channel.mention}."), ephemeral=True)

        await self._modal_button(ctx, "Container Builder", "Click below to write your container.", TextModal(
            "Container Builder", [("Text (markdown)", None, True, True), ("Image URL (optional)", None, False, False)], done))

    async def _modal_button(self, ctx, title, text, modal):
        async def open_modal(i):
            if i.user.id != ctx.author.id:
                return await i.response.send_message("This button isn't for you.", ephemeral=True)
            await i.response.send_modal(modal)
        b = ui.Button(label="Open Builder", style=discord.ButtonStyle.primary)
        b.callback = open_modal
        row = ui.ActionRow()
        row.add_item(b)
        await ctx.send(view=panel(ui.TextDisplay(f"### {title}\n{text}"), row))

    @commands.command(name="math", aliases=["calc"], extras={"perm": "None", "usage": "math <expression>"})
    async def math(self, ctx, *, expression: str):
        """Solve a math expression."""
        try:
            result = safe_eval(expression)
        except ZeroDivisionError:
            return await ctx.send(view=error("You can't divide by zero."))
        except Exception:
            return await show_usage(ctx)
        if isinstance(result, float) and result.is_integer():
            result = int(result)
        await ctx.send(view=box(ui.TextDisplay(f"**Expression:** `{expression}`\n**Result:** `{result}`")))

    # ================= IP & DOMAIN LOOKUPS =================
    @commands.group(name="ip", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def ip(self, ctx):
        """IP address lookup tools."""
        await ctx.invoke(self.bot.get_command("help"), command="ip")

    @staticmethod
    def _valid_ip(addr):
        try:
            return ipaddress.ip_address(addr)
        except ValueError:
            return None

    @ip.command(name="lookup", extras={"usage": "ip lookup <ip>"})
    async def ip_lookup(self, ctx, address: str):
        """Location and network info for an IP."""
        if not self._valid_ip(address):
            return await show_usage(ctx)
        d = await self.get_json(f"http://ip-api.com/json/{address}?fields=status,message,country,regionName,city,zip,lat,lon,timezone,isp,org,as,query,proxy,hosting")
        if not d or d.get("status") != "success":
            return await ctx.send(view=error("Couldn't look up that IP."))
        e = info_embed(f"IP Lookup — {d['query']}")
        for k, n in (("country", "Country"), ("regionName", "Region"), ("city", "City"), ("zip", "ZIP"), ("timezone", "Timezone"),
                     ("isp", "ISP"), ("org", "Org"), ("as", "ASN")):
            if d.get(k):
                e.add_field(name=n, value=str(d[k]))
        e.add_field(name="Location", value=f"{d.get('lat')}, {d.get('lon')}")
        e.add_field(name="Proxy / Hosting", value=f"{'Yes' if d.get('proxy') else 'No'} / {'Yes' if d.get('hosting') else 'No'}")
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @ip.command(name="whois", extras={"usage": "ip whois <ip>"})
    async def ip_whois(self, ctx, address: str):
        """RDAP/WHOIS info for an IP."""
        if not self._valid_ip(address):
            return await show_usage(ctx)
        d = await self.get_json(f"https://rdap.org/ip/{address}")
        if not d:
            return await ctx.send(view=error("No WHOIS data found."))
        e = info_embed(f"IP WHOIS — {address}")
        e.add_field(name="Name", value=d.get("name") or "Unknown")
        e.add_field(name="Range", value=f"{d.get('startAddress')} - {d.get('endAddress')}")
        e.add_field(name="Country", value=d.get("country") or "Unknown")
        e.add_field(name="Type", value=d.get("type") or "Unknown")
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @ip.command(name="abuse", extras={"usage": "ip abuse <ip>"})
    async def ip_abuse(self, ctx, address: str):
        """Abuse reports for an IP (AbuseIPDB)."""
        if not ABUSEIPDB_KEY:
            return await ctx.send(view=error("`ABUSEIPDB_KEY` is not set in `.env`."))
        d = await self.get_json("https://api.abuseipdb.com/api/v2/check", params={"ipAddress": address, "maxAgeInDays": 90},
                                headers={"Key": ABUSEIPDB_KEY, "Accept": "application/json"})
        if not d or "data" not in d:
            return await ctx.send(view=error("Couldn't check that IP."))
        x = d["data"]
        e = info_embed(f"IP Abuse — {address}")
        e.add_field(name="Abuse Score", value=f"{x.get('abuseConfidenceScore')}%")
        e.add_field(name="Reports (90d)", value=str(x.get("totalReports")))
        e.add_field(name="ISP", value=x.get("isp") or "Unknown")
        e.add_field(name="Usage", value=x.get("usageType") or "Unknown")
        e.add_field(name="Country", value=x.get("countryCode") or "Unknown")
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @ip.command(name="asn", extras={"usage": "ip asn <ip>"})
    async def ip_asn(self, ctx, address: str):
        """ASN info for an IP."""
        d = await self.get_json(f"http://ip-api.com/json/{address}?fields=status,as,asname,isp,org")
        if not d or d.get("status") != "success":
            return await ctx.send(view=error("Couldn't look up that IP."))
        await ctx.send(view=box(ui.TextDisplay(f"### ASN — {address}\n**ASN:** {d.get('as')}\n**Name:** {d.get('asname')}\n**ISP:** {d.get('isp')}\n**Org:** {d.get('org')}")))

    @ip.command(name="ptr", extras={"usage": "ip ptr <ip>"})
    async def ip_ptr(self, ctx, address: str):
        """Reverse DNS (PTR) for an IP."""
        try:
            host = (await asyncio.to_thread(socket.gethostbyaddr, address))[0]
        except Exception:
            return await ctx.send(view=error("No PTR record found."))
        await ctx.send(view=box(ui.TextDisplay(f"**PTR for** `{address}`: `{host}`")))

    @ip.command(name="subnet", extras={"usage": "ip subnet <cidr>"})
    async def ip_subnet(self, ctx, cidr: str):
        """Subnet calculator (e.g. 192.168.1.0/24)."""
        try:
            n = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            return await show_usage(ctx)
        hosts = list(n.hosts()) if n.num_addresses <= 65536 else None
        await ctx.send(view=box(ui.TextDisplay(
            f"### Subnet — {n}\n**Network:** {n.network_address}\n**Broadcast:** {getattr(n, 'broadcast_address', 'N/A')}\n"
            f"**Netmask:** {n.netmask}\n**Addresses:** {n.num_addresses:,}\n"
            + (f"**Usable:** {hosts[0]} - {hosts[-1]}" if hosts else ""))))

    @ip.command(name="ping", extras={"usage": "ip ping <host>"})
    async def ip_ping(self, ctx, host: str):
        """TCP ping a host (port 443/80)."""
        results = []
        for port in (443, 80):
            t = time.perf_counter()
            try:
                _, w = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
                results.append(f"**Port {port}:** {(time.perf_counter() - t) * 1000:.1f}ms")
                w.close()
            except Exception:
                results.append(f"**Port {port}:** unreachable")
        await ctx.send(view=box(ui.TextDisplay(f"### Ping — {host}\n" + "\n".join(results))))

    @commands.group(name="domain", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def domain(self, ctx):
        """Domain lookup tools."""
        await ctx.invoke(self.bot.get_command("help"), command="domain")

    @staticmethod
    def _clean(d):
        return d.lower().removeprefix("https://").removeprefix("http://").split("/")[0]

    @domain.command(name="lookup", extras={"usage": "domain lookup <domain>"})
    async def domain_lookup(self, ctx, name: str):
        """Registration info for a domain (RDAP)."""
        name = self._clean(name)
        d = await self.get_json(f"https://rdap.org/domain/{name}")
        if not d:
            return await ctx.send(view=error("No registration data found for that domain."))
        events = {ev.get("eventAction"): ev.get("eventDate", "")[:10] for ev in d.get("events", [])}
        registrar = next((v.get("vcardArray", [None, []])[1] for v in d.get("entities", []) if "registrar" in v.get("roles", [])), [])
        reg_name = next((x[3] for x in registrar if x[0] == "fn"), "Unknown") if registrar else "Unknown"
        e = info_embed(f"Domain — {name}")
        e.add_field(name="Registrar", value=reg_name)
        e.add_field(name="Registered", value=events.get("registration", "Unknown"))
        e.add_field(name="Expires", value=events.get("expiration", "Unknown"))
        e.add_field(name="Status", value=", ".join(d.get("status", [])[:4]) or "Unknown", inline=False)
        ns = [n.get("ldhName") for n in d.get("nameservers", [])]
        if ns:
            e.add_field(name="Nameservers", value="\n".join(ns[:6]), inline=False)
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @domain.command(name="dns", extras={"usage": "domain dns <domain>"})
    async def domain_dns(self, ctx, name: str):
        """DNS records for a domain."""
        name = self._clean(name)
        lines = []
        for t in ("A", "AAAA", "MX", "NS", "TXT", "CNAME"):
            d = await self.get_json("https://cloudflare-dns.com/dns-query", params={"name": name, "type": t},
                                    headers={"accept": "application/dns-json"})
            for a in (d or {}).get("Answer", [])[:5]:
                lines.append(f"`{t}` {a.get('data')[:200]}")
        await ctx.send(view=box(ui.TextDisplay(f"### DNS — {name}\n" + ("\n".join(lines) or "No records found."))))

    @domain.command(name="ip", extras={"usage": "domain ip <domain>"})
    async def domain_ip(self, ctx, name: str):
        """Resolve a domain to its IPs."""
        name = self._clean(name)
        try:
            infos = await asyncio.to_thread(socket.getaddrinfo, name, None)
        except Exception:
            return await ctx.send(view=error("Couldn't resolve that domain."))
        ips = sorted({i[4][0] for i in infos})
        await ctx.send(view=box(ui.TextDisplay(f"### {name}\n" + "\n".join(f"`{x}`" for x in ips))))

    @domain.command(name="ssl", extras={"usage": "domain ssl <domain>"})
    async def domain_ssl(self, ctx, name: str):
        """SSL certificate info for a domain."""
        name = self._clean(name)

        def fetch():
            c = ssl.create_default_context()
            with socket.create_connection((name, 443), timeout=6) as s:
                with c.wrap_socket(s, server_hostname=name) as ss:
                    return ss.getpeercert()
        try:
            cert = await asyncio.to_thread(fetch)
        except Exception as ex:
            return await ctx.send(view=error(f"Couldn't get SSL certificate: `{type(ex).__name__}`"))
        issuer = dict(x[0] for x in cert.get("issuer", []))
        exp = datetime.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
        sans = [v for k, v in cert.get("subjectAltName", []) if k == "DNS"]
        e = info_embed(f"SSL — {name}")
        e.add_field(name="Issuer", value=issuer.get("organizationName", "Unknown"))
        e.add_field(name="Valid From", value=cert.get("notBefore", "?"))
        e.add_field(name="Expires", value=f"{fmt(exp, 'D')} ({fmt(exp, 'R')})")
        e.add_field(name="Names", value=", ".join(sans[:10])[:1024] or "None", inline=False)
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @domain.command(name="availability", aliases=["available"], extras={"usage": "domain availability <domain>"})
    async def domain_availability(self, ctx, name: str):
        """Check if a domain looks available to register."""
        name = self._clean(name)
        async with self.session.get(f"https://rdap.org/domain/{name}") as r:
            status = r.status
        if status == 404:
            await ctx.send(view=success(f"`{name}` looks **available**!"))
        elif status < 400:
            await ctx.send(view=error(f"`{name}` is already **registered**."))
        else:
            await ctx.send(view=error("Couldn't check availability for that domain."))

    @domain.command(name="sub", aliases=["subdomains"], extras={"usage": "domain sub <domain>"})
    async def domain_sub(self, ctx, name: str):
        """Find public subdomains (from certificate logs)."""
        name = self._clean(name)
        async with ctx.typing():
            d = await self.get_json(f"https://crt.sh/?q=%25.{name}&output=json")
        subs = sorted({s.strip().lstrip("*.") for x in (d or []) for s in x.get("name_value", "").split("\n") if s.strip().endswith(name)})
        if not subs:
            return await ctx.send(view=error("No subdomains found."))
        await ctx.send(view=box(ui.TextDisplay(f"### Subdomains — {name} [{len(subs)}]\n" + "\n".join(f"`{s}`" for s in subs[:40])[:3800])))


async def setup(bot):
    await bot.add_cog(Utility(bot))
