import time
import datetime
import logging
import asyncio
import re
import weakref
import discord
from discord import ui
from discord.ext import commands, tasks
from cogs.help import show_usage
from utils import db, timeparse
from utils import emojis as E
from utils.ui import success, error, box, warning_moderator

MAX_TIMEOUT = 28 * 86400


def mod_done(text: str, reason: str | None = None, dm: bool | None = None) -> ui.LayoutView:
    """Channel wala result: '✅ | user has been ... ' + Reason + DM status (video jaisa)."""
    lines = [f"{E.TICK} | {text}"]
    if reason:
        lines.append(f"{E.ARROW} **Reason:** {reason}")
    if dm is not None:
        lines.append("-# Notified member via DM." if dm else "-# Could not notify member via DM.")
    return box(ui.TextDisplay("\n".join(lines)))


async def dm(user: discord.abc.User, text: str) -> bool:
    try:
        await user.send(text)
        return True
    except discord.HTTPException:
        return False


def split_time_reason(time_and_reason: str | None):
    """'1d Test reason' -> ('1d', 86400, 'Test reason')"""
    if not time_and_reason:
        return None, None, None
    first, _, rest = time_and_reason.partition(" ")
    secs = timeparse.parse(first)
    if secs is None:
        return None, None, time_and_reason
    return first, secs, rest.strip() or None


def can_act(ctx, target: discord.Member) -> str | None:
    """Role hierarchy check. Problem ho to error text return karta hai."""
    if target.id == ctx.author.id:
        return "You can't use this on yourself."
    if target.id == ctx.guild.owner_id:
        return "You can't take action on the server owner."
    if target.id == ctx.bot.user.id:
        return "I can't take action on myself."
    if ctx.author.id != ctx.guild.owner_id and target.top_role >= ctx.author.top_role:
        return "You can't take action on a member with an equal or higher role."
    if target.top_role >= ctx.guild.me.top_role:
        return "My role must be higher than that member's top role."
    return None


class Moderation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.snipes: dict[int, discord.Message] = {}
        self.editsnipes: dict[int, tuple[discord.Message, discord.Message]] = {}
        self.ghostpings: dict[int, discord.Message] = {}
        self.reactionsnipes = {}
        self.warning_locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS tempbans (guild_id INTEGER, user_id INTEGER, unban_at INTEGER, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS warnings (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, user_id INTEGER, mod_id INTEGER, reason TEXT, created INTEGER);
        CREATE TABLE IF NOT EXISTS warning_thresholds (guild_id INTEGER, count INTEGER, action TEXT, PRIMARY KEY(guild_id,count));
        CREATE TABLE IF NOT EXISTS autoroles (guild_id INTEGER, role_id INTEGER, PRIMARY KEY (guild_id, role_id));
        """)
        await db.conn.commit()
        self.unban_loop.start()

    async def cog_unload(self):
        self.unban_loop.cancel()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def record_case(self, ctx, kind, user, reason):
        getter = getattr(self.bot, 'get_cog', None)
        cases = getter('CaseBook') if getter else None
        if cases:
            try:
                await cases.record(ctx.guild.id, kind, user.id, ctx.author.id, reason)
            except Exception:
                logging.exception('Could not save moderation case')

    # ================= TEMPBAN AUTO-UNBAN =================
    @tasks.loop(seconds=30)
    async def unban_loop(self):
        rows = await db.fetchall("SELECT guild_id, user_id FROM tempbans WHERE unban_at<=?", int(time.time()))
        for gid, uid in rows:
            guild = self.bot.get_guild(gid)
            if guild:
                try:
                    await guild.unban(discord.Object(id=uid), reason="Tempban expired")
                except discord.HTTPException:
                    pass
            await db.execute("DELETE FROM tempbans WHERE guild_id=? AND user_id=?", gid, uid)

    @unban_loop.before_loop
    async def before_unban(self):
        await self.bot.wait_until_ready()

    # ================= BASIC MODERATION =================
    @commands.command(name="kick", extras={"perm": "Kick Members", "usage": "kick <@user> [reason]"})
    @commands.has_permissions(kick_members=True)
    @commands.bot_has_permissions(kick_members=True)
    async def kick(self, ctx, user: discord.Member, *, reason: str = "No reason provided"):
        """Kick a member from the server with an optional reason."""
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        sent = await dm(user, f"You have been kicked from **{ctx.guild.name}**.\n**Reason:** {reason}")
        await user.kick(reason=f"{ctx.author} | {reason}")
        await self.record_case(ctx, 'kick', user, reason)
        await ctx.send(view=mod_done(f"**{user.name}** has been kicked.", reason, sent))

    @commands.command(name="ban", extras={"perm": "Ban Members", "usage": "ban <@user> [reason]"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def ban(self, ctx, user: discord.User, *, reason: str = "No reason provided"):
        """Ban a user from the server with an optional reason."""
        member = ctx.guild.get_member(user.id)
        if member and (msg := can_act(ctx, member)):
            return await ctx.send(view=error(msg))
        sent = await dm(user, f"You have been banned from **{ctx.guild.name}**.\n**Reason:** {reason}") if member else None
        await ctx.guild.ban(user, reason=f"{ctx.author} | {reason}", delete_message_days=0)
        await self.record_case(ctx, 'ban', user, reason)
        await ctx.send(view=mod_done(f"**{user.name}** has been banned.", reason, sent))

    @commands.command(name="unban", extras={"perm": "Ban Members", "usage": "unban <user_id> [reason]"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def unban(self, ctx, user: discord.User, *, reason: str = "No reason provided"):
        """Unban a user using their ID."""
        try:
            await ctx.guild.unban(user, reason=f"{ctx.author} | {reason}")
        except discord.NotFound:
            return await ctx.send(view=error(f"**{user.name}** is not banned."))
        await db.execute("DELETE FROM tempbans WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        await self.record_case(ctx, 'unban', user, reason)
        await ctx.send(view=mod_done(f"**{user.name}** has been unbanned.", reason))

    @commands.command(name="tempban", extras={"perm": "Ban Members", "usage": "tempban <@user> [time]\n[reason]"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def tempban(self, ctx, user: discord.Member, *, time_and_reason: str = None):
        """Ban a user for a set duration with an optional reason for the moderation."""
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        label, secs, reason = split_time_reason(time_and_reason)
        if not secs:
            label, secs = "1d", 86400
        reason = reason or "No reason provided"
        sent = await dm(user, f"You have been temporarily banned from **{ctx.guild.name}** for **{label}**.\n"
                              f"**Reason:** {reason}\nYou will be automatically unbanned after the duration expires.")
        await ctx.guild.ban(user, reason=f"{ctx.author} | Tempban {label} | {reason}", delete_message_days=0)
        await db.execute("INSERT OR REPLACE INTO tempbans VALUES (?, ?, ?)", ctx.guild.id, user.id, int(time.time() + secs))
        await self.record_case(ctx, 'tempban', user, f'{label} — {reason}')
        await ctx.send(view=mod_done(f"**{user.name}** has been temporarily banned for **{label}**.", reason, sent))

    @commands.command(name="softban", extras={"perm": "Ban Members", "usage": "softban <@user> [reason]"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def softban(self, ctx, user: discord.Member, *, reason: str = "No reason provided"):
        """Ban and instantly unban a member to delete their recent messages."""
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        sent = await dm(user, f"You have been softbanned from **{ctx.guild.name}**.\n"
                              f"**Reason:** {reason} You may rejoin with a valid invite.")
        await ctx.guild.ban(user, reason=f"{ctx.author} | Softban | {reason}", delete_message_days=7)
        await ctx.guild.unban(user, reason="Softban")
        await self.record_case(ctx, 'softban', user, reason)
        await ctx.send(view=mod_done(f"**{user.name}** has been softbanned.", reason, sent))

    @commands.command(name="mute", aliases=["timeout"], extras={"perm": "Moderate Members", "usage": "mute <@user> [time]\n[reason]"})
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(moderate_members=True)
    async def mute(self, ctx, user: discord.Member, *, time_and_reason: str = None):
        """Timeout a member for a set duration."""
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        label, secs, reason = split_time_reason(time_and_reason)
        if not secs:
            label, secs = "28d", MAX_TIMEOUT
        if secs > MAX_TIMEOUT:
            return await ctx.send(view=error("Mute duration can't be longer than **28d**."))
        reason = reason or "No reason provided"
        await user.timeout(datetime.timedelta(seconds=secs), reason=f"{ctx.author} | {reason}")
        await self.record_case(ctx, 'mute', user, f'{label} — {reason}')
        sent = await dm(user, f"You have been muted in **{ctx.guild.name}** for **{label}**.\n**Reason:** {reason}")
        await ctx.send(view=mod_done(f"**{user.name}** has been muted for **{label}**.", reason, sent))

    @commands.command(name="unmute", aliases=["untimeout"], extras={"perm": "Moderate Members", "usage": "unmute <@user>"})
    @commands.has_permissions(moderate_members=True)
    @commands.bot_has_permissions(moderate_members=True)
    async def unmute(self, ctx, user: discord.Member):
        """Remove a member's timeout."""
        if not user.is_timed_out():
            return await ctx.send(view=error(f"**{user.name}** is not muted."))
        await user.timeout(None, reason=f"Unmuted by {ctx.author}")
        await self.record_case(ctx, 'unmute', user, 'Timeout removed')
        sent = await dm(user, f"You have been unmuted in **{ctx.guild.name}**.")
        await ctx.send(view=mod_done(f"**{user.name}** has been unmuted.", None, sent))

    # ================= WARNINGS =================
    @commands.command(name="warn", extras={"perm": "Moderate Members", "usage": "warn <@user> [reason]"})
    @commands.has_permissions(moderate_members=True)
    async def warn(self, ctx, user: discord.Member, *, reason: str = "No reason provided"):
        """Warn a member."""
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        lock = self.warning_locks.setdefault((ctx.guild.id, user.id), asyncio.Lock())
        async with lock:
            await db.execute("INSERT INTO warnings (guild_id, user_id, mod_id, reason, created) VALUES (?, ?, ?, ?, ?)",
                             ctx.guild.id, user.id, ctx.author.id, reason, int(time.time()))
            await self.record_case(ctx, 'warn', user, reason)
            count = (await db.fetchone("SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id))[0]
            threshold = await db.fetchone('SELECT action FROM warning_thresholds WHERE guild_id=? AND count=?', ctx.guild.id, count)
            result = None
            if threshold:
                action = threshold[0]
                try:
                    if action == 'mute':
                        await user.timeout(datetime.timedelta(minutes=10), reason=f'Warning threshold {count}')
                    elif action == 'kick':
                        await user.kick(reason=f'Warning threshold {count}')
                    else:
                        await user.ban(delete_message_seconds=0, reason=f'Warning threshold {count}')
                except discord.HTTPException:
                    result = f'Automatic {action} failed.'
                else:
                    result = f'Automatic {action} applied.'
                    await self.record_case(ctx, action, user, f'Warning threshold {count}')
        sent = await dm(user, f"You have received a warning in **{ctx.guild.name}**.\n**Reason:** {reason}\n**Warning #{count}**")
        text = f"**{user.name}** has been warned. (Warning #{count})" + (f' {result}' if result else '')
        await ctx.send(view=mod_done(text, reason, sent))

    @commands.command(name='warnthreshold')
    @commands.has_guild_permissions(manage_guild=True)
    async def warnthreshold(self, ctx, count: str, action: str = None):
        """Set or remove an automatic warning threshold."""
        if count.lower() == 'remove':
            if not action or not action.isdigit() or not 1 <= int(action) <= 100:
                return await ctx.send(view=error('Use `warnthreshold remove <count>`.'))
            await db.execute('DELETE FROM warning_thresholds WHERE guild_id=? AND count=?', ctx.guild.id, int(action))
            return await ctx.send(view=success('Warning threshold removed.'))
        if not count.isdigit() or not 1 <= int(count) <= 100 or not action or action.lower() not in ('mute', 'kick', 'ban'):
            return await ctx.send(view=error('Use `warnthreshold <1–100> <mute|kick|ban>`.'))
        await db.execute('INSERT OR REPLACE INTO warning_thresholds VALUES (?, ?, ?)', ctx.guild.id, int(count), action.lower())
        note = ' (10 minutes)' if action.lower() == 'mute' else ''
        await ctx.send(view=success(f'At **{count}** warnings: **{action.lower()}**{note}.'))

    @commands.command(name='warnthresholds')
    async def warnthresholds(self, ctx):
        """List automatic warning thresholds."""
        rows = await db.fetchall('SELECT count,action FROM warning_thresholds WHERE guild_id=? ORDER BY count', ctx.guild.id)
        body = '\n'.join(f'**{count}** → **{action}**' + (' (10 minutes)' if action == 'mute' else '') for count, action in rows)
        await ctx.send(view=box(ui.TextDisplay('### Warning Thresholds\n' + (body or 'None.'))))

    @commands.command(name="warnings", aliases=["warns"], extras={"perm": "Moderate Members", "usage": "warnings <@user>"})
    @commands.has_permissions(moderate_members=True)
    async def warnings(self, ctx, user: discord.Member):
        """View a member's warnings."""
        rows = await db.fetchall("SELECT id, mod_id, reason, created FROM warnings WHERE guild_id=? AND user_id=? ORDER BY created,id",
                                 ctx.guild.id, user.id)
        if not rows:
            return await ctx.send(view=error(f"**{user.name}** has no warnings."))
        body = "\n".join(f"**#{i}** • {r[2]}\n-# by {warning_moderator(r[1])} • <t:{r[3]}:R>" for i, r in enumerate(rows[-15:], 1))
        await ctx.send(view=box(ui.TextDisplay(f"### Warnings for {user.name}\nTotal: **{len(rows)}**\n\n{body}")),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="clearwarn", aliases=["clearwarns"], extras={"perm": "Moderate Members", "usage": "clearwarn <@user>"})
    @commands.has_permissions(moderate_members=True)
    async def clearwarn(self, ctx, user: discord.Member):
        """Clear all warnings of a member."""
        await db.execute("DELETE FROM warnings WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        await ctx.send(view=success(f"Cleared all warnings for **{user.name}**."))

    # ================= MESSAGES =================
    @commands.command(name="purge", extras={"perm": "Manage Messages", "usage": "purge <amount> [@user] | purge <bots|images|links|embeds|user|contains|startswith|mentions|humans> ..."})
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def purge(self, ctx, *, spec: str = '10'):
        """Delete messages by count, member or content filter."""
        args = spec.split()
        if not args:
            return await show_usage(ctx)
        mode, rest = args[0].lower(), args[1:]
        limit, maximum, predicate = 100, 100, None
        if mode.isdigit():
            if len(rest) > 1 or not 1 <= int(mode) <= 500:
                return await ctx.send(view=error('Choose a count from 1 to 500.'))
            limit, maximum = int(mode), int(mode)
            if rest:
                try:
                    member = await commands.MemberConverter().convert(ctx, rest[0])
                except commands.BadArgument:
                    return await ctx.send(view=error('Member not found.'))
                predicate = lambda message: message.author.id == member.id
        elif mode == 'user':
            if len(rest) != 1:
                return await ctx.send(view=error('Use `purge user <user>` to remove their messages in this channel.'))
            try:
                user = await commands.UserConverter().convert(ctx, rest[0])
            except commands.BadArgument:
                return await ctx.send(view=error('User not found.'))
            limit, maximum = None, None
            predicate = lambda message: message.author.id == user.id
        else:
            predicates = {
                'bots': lambda message: message.author.bot,
                'humans': lambda message: not message.author.bot,
                'images': lambda message: bool(message.attachments or any(embed.image for embed in message.embeds)),
                'links': lambda message: bool(re.search(r'https?://\S+', message.content, re.I)),
                'embeds': lambda message: bool(message.embeds),
                'mentions': lambda message: bool(message.mentions),
            }
            if mode in ('contains', 'startswith'):
                if not rest:
                    return await ctx.send(view=error('Provide the text to match.'))
                text = rest.pop(0).casefold()
                predicate = (lambda message: text in message.content.casefold()) if mode == 'contains' else (lambda message: message.content.casefold().startswith(text))
            else:
                predicate = predicates.get(mode)
            if predicate is None or len(rest) > 1 or (rest and (not rest[0].isdigit() or not 1 <= int(rest[0]) <= 100)):
                return await ctx.send(view=error('Choose a valid purge filter and a count from 1 to 100.'))
            maximum = int(rest[0]) if rest else 100
        selected = 0
        def matches(message):
            nonlocal selected
            if message.id == ctx.message.id or (maximum is not None and selected >= maximum):
                return False
            if predicate is None or predicate(message):
                selected += 1
                return True
            return False
        try:
            await ctx.message.delete()
            deleted = await ctx.channel.purge(limit=limit, check=matches)
        except discord.HTTPException:
            return await ctx.send(view=error('I could not delete the requested messages.'))
        await ctx.send(view=success(f"Deleted **{len(deleted)}** messages."), delete_after=4)

    @commands.command(name="cleanup", extras={"perm": "Manage Messages", "usage": "cleanup [amount]"})
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True)
    async def cleanup(self, ctx, amount: int = 50):
        """Delete the bot's messages and command messages."""
        prefixes = tuple(await self.bot.get_prefix(ctx.message))
        deleted = await ctx.channel.purge(limit=min(amount, 200),
                                          check=lambda m: m.author == self.bot.user or m.content.startswith(prefixes))
        await ctx.send(view=success(f"Cleaned up **{len(deleted)}** messages."), delete_after=4)

    @commands.command(name="snipe", extras={"perm": "Manage Messages"})
    @commands.has_permissions(manage_messages=True)
    async def snipe(self, ctx):
        """Show the last deleted message in this channel."""
        m = self.snipes.get(ctx.channel.id)
        if not m:
            return await ctx.send(view=error("There is nothing to snipe."))
        e = discord.Embed(color=0xFFFFFF, description=m.content or "*No text*", timestamp=m.created_at)
        e.set_author(name=m.author.name, icon_url=m.author.display_avatar.url)
        if m.attachments:
            e.set_image(url=m.attachments[0].proxy_url)
        await ctx.send(embed=e)

    @commands.command(name="editsnipe", aliases=["esnipe", "es"], extras={"perm": "Manage Messages"})
    @commands.has_permissions(manage_messages=True)
    async def editsnipe(self, ctx):
        """Show the last edited message in this channel."""
        pair = self.editsnipes.get(ctx.channel.id)
        if not pair:
            return await ctx.send(view=error("There is nothing to snipe."))
        before, after = pair
        e = discord.Embed(color=0xFFFFFF, timestamp=after.edited_at or after.created_at)
        e.set_author(name=before.author.name, icon_url=before.author.display_avatar.url)
        e.add_field(name="Before", value=before.content[:1024] or "*No text*", inline=False)
        e.add_field(name="After", value=after.content[:1024] or "*No text*", inline=False)
        await ctx.send(embed=e)

    @commands.command(name="reactionsnipe", aliases=["rs"], extras={"perm": "Manage Messages"})
    @commands.has_permissions(manage_messages=True)
    async def reactionsnipe(self, ctx):
        """Show the most recently removed reaction in this channel."""
        data = self.reactionsnipes.get(ctx.channel.id)
        if not data:
            return await ctx.send(view=error("There are no removed reactions to snipe."))
        emoji, user_id, message_id, timestamp = data
        await ctx.send(view=box(ui.TextDisplay(f"{emoji} removed by <@{user_id}> · <t:{timestamp}:R>\n-# Message: {message_id}")),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload):
        if not payload.guild_id or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        member = guild.get_member(payload.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(payload.user_id)
            except discord.HTTPException:
                return
        if member.bot:
            return
        self.reactionsnipes[payload.channel_id] = (str(payload.emoji), payload.user_id, payload.message_id, int(time.time()))

    @commands.command(name="ghostping", extras={"perm": "Manage Messages"})
    @commands.has_permissions(manage_messages=True)
    async def ghostping(self, ctx):
        """Show the last ghost ping in this channel."""
        m = self.ghostpings.get(ctx.channel.id)
        if not m:
            return await ctx.send(view=error("No ghost pings found in this channel."))
        pinged = ", ".join(u.mention for u in m.mentions) or ", ".join(r.mention for r in m.role_mentions)
        e = discord.Embed(color=0xFFFFFF, title="Ghost Ping Detected", description=m.content, timestamp=m.created_at)
        e.set_author(name=m.author.name, icon_url=m.author.display_avatar.url)
        e.add_field(name="Pinged", value=pinged or "Unknown")
        await ctx.send(embed=e)

    @commands.Cog.listener()
    async def on_message_delete(self, m: discord.Message):
        if m.author.bot or not m.guild:
            return
        self.snipes[m.channel.id] = m
        if m.mentions or m.role_mentions:
            self.ghostpings[m.channel.id] = m

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.author.bot or not before.guild or before.content == after.content:
            return
        self.editsnipes[before.channel.id] = (before, after)

    # ================= CHANNEL CONTROL =================
    async def _perm(self, ctx, channel, *, send=..., view=..., done=""):
        ow = channel.overwrites_for(ctx.guild.default_role)
        if send is not ...:
            ow.send_messages = send  # None = default (unlock)
        if view is not ...:
            ow.view_channel = view
        await channel.set_permissions(ctx.guild.default_role, overwrite=ow, reason=f"By {ctx.author}")
        await ctx.send(view=success(f"{channel.mention} has been **{done}**."))

    @commands.command(name="lock", extras={"perm": "Manage Channels", "usage": "lock [#channel]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def lock(self, ctx, channel: discord.TextChannel = None):
        """Lock a channel for @everyone."""
        await self._perm(ctx, channel or ctx.channel, send=False, done="locked")

    @commands.command(name="unlock", extras={"perm": "Manage Channels", "usage": "unlock [#channel]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def unlock(self, ctx, channel: discord.TextChannel = None):
        """Unlock a channel for @everyone."""
        await self._perm(ctx, channel or ctx.channel, send=None, done="unlocked")

    @commands.command(name="hide", extras={"perm": "Manage Channels", "usage": "hide [#channel]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def hide(self, ctx, channel: discord.abc.GuildChannel = None):
        """Hide a channel from @everyone."""
        await self._perm(ctx, channel or ctx.channel, view=False, done="hidden")

    @commands.command(name="unhide", aliases=['reveal'], extras={"perm": "Manage Channels", "usage": "unhide [#channel]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def unhide(self, ctx, channel: discord.abc.GuildChannel = None):
        """Unhide a channel for @everyone."""
        await self._perm(ctx, channel or ctx.channel, view=None, done="unhidden")

    @commands.command(name="slowmode", extras={"perm": "Manage Channels", "usage": "slowmode [time|off]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def slowmode(self, ctx, duration: str = "off"):
        """Set slowmode for this channel (e.g. 10s, 1m, off)."""
        secs = 0 if duration.lower() in ("off", "0") else timeparse.parse(duration if not duration.isdigit() else duration + "s")
        if secs is None or secs > 21600:
            return await show_usage(ctx)
        await ctx.channel.edit(slowmode_delay=secs)
        await ctx.send(view=success("Slowmode has been **disabled**." if secs == 0 else f"Slowmode set to **{duration}**."))

    # ================= MEMBERS & ROLES =================
    @commands.command(name="nick", aliases=["nickname"], extras={"perm": "Manage Nicknames", "usage": "nick <@user> [nickname]"})
    @commands.has_permissions(manage_nicknames=True)
    @commands.bot_has_permissions(manage_nicknames=True)
    async def nick(self, ctx, user: discord.Member, *, nickname: str = None):
        """Change or reset a member's nickname."""
        await user.edit(nick=nickname)
        await ctx.send(view=success(f"Nickname for **{user.name}** {'set to **' + nickname + '**' if nickname else 'has been reset'}."))

    async def _role_check(self, ctx, role: discord.Role):
        if role >= ctx.guild.me.top_role or role.managed:
            await ctx.send(view=error("I can't manage that role (it is higher than mine or managed)."))
            return False
        if ctx.author.id != ctx.guild.owner_id and role >= ctx.author.top_role:
            await ctx.send(view=error("That role is equal to or higher than your top role."))
            return False
        return True

    @commands.command(name="ar", aliases=["addrole", "giverole"], extras={"perm": "Manage Roles", "usage": "ar <@user> <@role>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def ar(self, ctx, user: discord.Member, *, role: discord.Role):
        """Add a role to a member."""
        if await self._role_check(ctx, role):
            await user.add_roles(role, reason=f"By {ctx.author}")
            await ctx.send(view=success(f"Added {role.mention} to **{user.name}**."))

    @commands.command(name="rr", aliases=["removerole", "takerole"], extras={"perm": "Manage Roles", "usage": "rr <@user> <@role>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def rr(self, ctx, user: discord.Member, *, role: discord.Role):
        """Remove a role from a member."""
        if await self._role_check(ctx, role):
            await user.remove_roles(role, reason=f"By {ctx.author}")
            await ctx.send(view=success(f"Removed {role.mention} from **{user.name}**."))

    @commands.group(name="role", invoke_without_command=True, extras={"perm": "Manage Roles"}, case_insensitive=True)
    async def role(self, ctx):
        """Add or remove roles from members."""
        await ctx.invoke(self.bot.get_command("help"), command="role")

    @role.command(name="add", extras={"perm": "Manage Roles", "usage": "role add <@user> <@role>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def role_add(self, ctx, user: discord.Member, *, role: discord.Role):
        """Add a role to a member."""
        await self.ar(ctx, user, role=role)

    @role.command(name="remove", extras={"perm": "Manage Roles", "usage": "role remove <@user> <@role>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def role_remove(self, ctx, user: discord.Member, *, role: discord.Role):
        """Remove a role from a member."""
        await self.rr(ctx, user, role=role)

    @commands.command(name="rolecreate", extras={"perm": "Manage Roles", "usage": "rolecreate <name> [#hexcolor]"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def rolecreate(self, ctx, name: str, color: discord.Colour = discord.Colour.default()):
        """Create a new role."""
        r = await ctx.guild.create_role(name=name, colour=color, reason=f"By {ctx.author}")
        await ctx.send(view=success(f"Created role {r.mention}."))

    @commands.command(name="roledelete", extras={"perm": "Manage Roles", "usage": "roledelete <@role>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def roledelete(self, ctx, *, role: discord.Role):
        """Delete a role."""
        if await self._role_check(ctx, role):
            await role.delete(reason=f"By {ctx.author}")
            await ctx.send(view=success(f"Deleted role **{role.name}**."))

    @commands.command(name="roleinfo", aliases=["ri"], extras={"perm": "None", "usage": "roleinfo <@role>"})
    async def roleinfo(self, ctx, *, role: discord.Role):
        """View information about a role."""
        e = discord.Embed(color=role.colour if role.colour.value else 0xFFFFFF, title=role.name)
        e.add_field(name="ID", value=f"`{role.id}`")
        e.add_field(name="Color", value=str(role.colour))
        e.add_field(name="Members", value=str(len(role.members)))
        e.add_field(name="Position", value=str(role.position))
        e.add_field(name="Mentionable", value="Yes" if role.mentionable else "No")
        e.add_field(name="Hoisted", value="Yes" if role.hoist else "No")
        e.add_field(name="Created", value=discord.utils.format_dt(role.created_at, "R"))
        if role.display_icon and isinstance(role.display_icon, discord.Asset):
            e.set_thumbnail(url=role.display_icon.url)
        await ctx.send(embed=e)

    @commands.command(name="roleicon", extras={"perm": "Manage Roles", "usage": "roleicon <@role> <emoji|attachment>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def roleicon(self, ctx, role: discord.Role, emoji: discord.PartialEmoji = None):
        """Set a role icon when Discord supports it for this server."""
        if ctx.message.attachments:
            data = await ctx.message.attachments[0].read()
        elif emoji and emoji.is_custom_emoji():
            data = await emoji.read()
        else:
            return await show_usage(ctx)
        try:
            await role.edit(display_icon=data, reason=f"By {ctx.author}")
        except discord.HTTPException:
            return await ctx.send(view=error("Discord did not accept the role icon. Check server support, role permissions and image format."))
        await ctx.send(view=success(f"Updated icon for {role.mention}."))

    # ================= LIST =================
    @commands.group(name="list", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def list_(self, ctx):
        """List boosters, bots, bans, roles or members in a role."""
        await ctx.invoke(self.bot.get_command("help"), command="list")

    async def _send_list(self, ctx, title, items):
        if not items:
            return await ctx.send(view=error(f"No {title.lower()} found."))
        shown = items[:40]
        more = f"\n-# ...and {len(items) - 40} more" if len(items) > 40 else ""
        body = "\n".join(f"`{i}.` {x}" for i, x in enumerate(shown, 1))
        await ctx.send(view=box(ui.TextDisplay(f"### {title} [{len(items)}]\n{body}{more}")))

    @list_.command(name="boosters")
    async def list_boosters(self, ctx):
        """List server boosters."""
        await self._send_list(ctx, "Boosters", [f"{m.mention} • <t:{int(m.premium_since.timestamp())}:R>" for m in ctx.guild.premium_subscribers])

    @list_.command(name="bots")
    async def list_bots(self, ctx):
        """List bots in the server."""
        await self._send_list(ctx, "Bots", [f"{m.mention} (`{m.id}`)" for m in ctx.guild.members if m.bot])

    @list_.command(name="bans", extras={"perm": "Ban Members"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def list_bans(self, ctx):
        """List banned users."""
        bans = [f"{b.user.name} (`{b.user.id}`)" async for b in ctx.guild.bans(limit=500)]
        await self._send_list(ctx, "Bans", bans)

    @list_.command(name="roles")
    async def list_roles(self, ctx):
        """List server roles."""
        await self._send_list(ctx, "Roles", [f"{r.mention} • {len(r.members)} members" for r in reversed(ctx.guild.roles[1:])])

    @list_.command(name="inrole", extras={"usage": "list inrole <@role>"})
    async def list_inrole(self, ctx, *, role: discord.Role):
        """List members who have a role."""
        await self._send_list(ctx, f"Members in {role.name}", [f"{m.mention} (`{m.id}`)" for m in role.members])

    # ================= AUTOROLE =================
    @commands.group(name="autorole", invoke_without_command=True, extras={"perm": "Manage Roles"}, case_insensitive=True)
    async def autorole(self, ctx):
        """Give roles to new members automatically."""
        await ctx.invoke(self.bot.get_command("help"), command="autorole")

    @autorole.command(name="add", extras={"perm": "Manage Roles", "usage": "autorole add <@role>"})
    @commands.has_permissions(manage_roles=True)
    async def autorole_add(self, ctx, *, role: discord.Role):
        """Add an autorole."""
        if not await self._role_check(ctx, role):
            return
        await db.execute("INSERT OR IGNORE INTO autoroles VALUES (?, ?)", ctx.guild.id, role.id)
        await ctx.send(view=success(f"{role.mention} will now be given to new members."))

    @autorole.command(name="remove", extras={"perm": "Manage Roles", "usage": "autorole remove <@role>"})
    @commands.has_permissions(manage_roles=True)
    async def autorole_remove(self, ctx, *, role: discord.Role):
        """Remove an autorole."""
        await db.execute("DELETE FROM autoroles WHERE guild_id=? AND role_id=?", ctx.guild.id, role.id)
        await ctx.send(view=success(f"{role.mention} removed from autoroles."))

    @autorole.command(name="show", extras={"perm": "None"})
    async def autorole_show(self, ctx):
        """Show the autoroles."""
        rows = await db.fetchall("SELECT role_id FROM autoroles WHERE guild_id=?", ctx.guild.id)
        await self._send_list(ctx, "Autoroles", [f"<@&{r[0]}>" for r in rows])

    @autorole.command(name="off", extras={"perm": "Manage Roles"})
    @commands.has_permissions(manage_roles=True)
    async def autorole_off(self, ctx):
        """Remove all configured autoroles."""
        await db.execute("DELETE FROM autoroles WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success("Autoroles disabled."))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        rows = await db.fetchall("SELECT role_id FROM autoroles WHERE guild_id=?", member.guild.id)
        roles = [r for r in (member.guild.get_role(x[0]) for x in rows) if r and r < member.guild.me.top_role]
        if roles:
            try:
                await member.add_roles(*roles, reason="Autorole")
            except discord.HTTPException:
                pass

    # ================= CHANNEL =================
    @commands.group(name="channel", invoke_without_command=True, extras={"perm": "Manage Channels"}, case_insensitive=True)
    async def channel(self, ctx):
        """Create, rename, move channels or change their topic."""
        await ctx.invoke(self.bot.get_command("help"), command="channel")

    @channel.command(name="list")
    @commands.guild_only()
    async def channel_list(self, ctx):
        """List the channels visible to you."""
        command = self.bot.get_command('channellist')
        if command is None:
            return await ctx.send(view=error('Channel listing is unavailable.'))
        await ctx.invoke(command)

    @channel.command(name="create", extras={"perm": "Manage Channels", "usage": "channel create <name> [text|voice]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def channel_create(self, ctx, name: str, kind: str = "text"):
        """Create a text or voice channel."""
        maker = ctx.guild.create_voice_channel if kind.lower() == "voice" else ctx.guild.create_text_channel
        ch = await maker(name, category=ctx.channel.category, reason=f"By {ctx.author}")
        await ctx.send(view=success(f"Created {ch.mention}."))

    @channel.command(name="rename", extras={"perm": "Manage Channels", "usage": "channel rename [#channel] <name>"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def channel_rename(self, ctx, channel: discord.abc.GuildChannel | None = None, *, name: str):
        """Rename a channel."""
        channel = channel or ctx.channel
        await channel.edit(name=name, reason=f"By {ctx.author}")
        await ctx.send(view=success(f"Renamed channel to {channel.mention}."))

    @channel.command(name="move", extras={"perm": "Manage Channels", "usage": "channel move <#channel> <category>"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def channel_move(self, ctx, channel: discord.abc.GuildChannel, *, category: discord.CategoryChannel):
        """Move a channel to another category."""
        await channel.edit(category=category, reason=f"By {ctx.author}")
        await ctx.send(view=success(f"Moved {channel.mention} to **{category.name}**."))

    @channel.command(name="topic", extras={"perm": "Manage Channels", "usage": "channel topic <text>"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def channel_topic(self, ctx, *, topic: str):
        """Change this channel's topic."""
        await ctx.channel.edit(topic=topic, reason=f"By {ctx.author}")
        await ctx.send(view=success("Channel topic updated."))

    # ================= DELETE =================
    @commands.group(name="delete", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def delete(self, ctx):
        """Delete channels, roles or emojis."""
        await ctx.invoke(self.bot.get_command("help"), command="delete")

    @delete.command(name="channel", extras={"perm": "Manage Channels", "usage": "delete channel [#channel]"})
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def delete_channel(self, ctx, channel: discord.abc.GuildChannel = None):
        """Delete a channel."""
        channel = channel or ctx.channel
        await channel.delete(reason=f"By {ctx.author}")
        if channel.id != ctx.channel.id:
            await ctx.send(view=success(f"Deleted **#{channel.name}**."))

    @delete.command(name="role", extras={"perm": "Manage Roles", "usage": "delete role <@role>"})
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def delete_role(self, ctx, *, role: discord.Role):
        """Delete a role."""
        await self.roledelete(ctx, role=role)

    @delete.command(name="emoji", extras={"perm": "Manage Expressions", "usage": "delete emoji <emoji>"})
    @commands.has_permissions(manage_expressions=True)
    @commands.bot_has_permissions(manage_expressions=True)
    async def delete_emoji(self, ctx, emoji: discord.Emoji):
        """Delete a server emoji."""
        if emoji.guild_id != ctx.guild.id:
            return await ctx.send(view=error("That emoji is not from this server."))
        await emoji.delete(reason=f"By {ctx.author}")
        await ctx.send(view=success(f"Deleted emoji **:{emoji.name}:**."))


async def setup(bot):
    await bot.add_cog(Moderation(bot))
