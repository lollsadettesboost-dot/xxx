import time
import datetime
import logging
import asyncio
import re
import weakref
import uuid
from collections import deque
import discord
from discord import ui
from discord.ext import commands, tasks
from cogs.help import show_usage
from utils import db, timeparse
from utils import emojis as E
from utils.ui import ACCENT, success, error, box, warning_moderator

MAX_TIMEOUT = 28 * 86400
SNIPE_LIMIT = 10


def _snipe_quote(content):
    text = discord.utils.escape_mentions((content or '*No text*')[:1500])
    return '\n'.join(f'> {line}' for line in text.splitlines()) or '> *No text*'


class SnipeView(ui.LayoutView):
    def __init__(self, ctx, cog, edited=False, index=0):
        super().__init__(timeout=300)
        self.ctx, self.cog, self.edited, self.index = ctx, cog, edited, index
        history = self._history()
        if not history:
            self.add_item(ui.Container(ui.TextDisplay('There is nothing to snipe.'), accent_colour=0xFFFFFF))
            return
        self.index = min(index, len(history) - 1)
        entry = history[self.index]
        before = entry[0]
        after = entry[1] if edited else None
        timestamp = entry[2] if edited else entry[1]
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(before.author.display_name))[:150]
        text = f'## {name}\n{_snipe_quote(before.content)}'
        if edited:
            text += f'\n-# Now\n{_snipe_quote(after.content)}'
        avatar = before.author.display_avatar.url
        children = [ui.Section(ui.TextDisplay(text), accessory=ui.Thumbnail(media=avatar))]
        if not edited and before.attachments:
            attachment = before.attachments[0]
            url = attachment.proxy_url
            if (getattr(attachment, 'content_type', '') or '').startswith('image/'):
                children.append(ui.MediaGallery(discord.MediaGalleryItem(media=url)))
            else:
                children.append(ui.TextDisplay(f'[Attachment]({url})'))
        unit = 'edits' if edited else 'messages'
        action = 'Edited' if edited else 'Deleted'
        children.append(ui.TextDisplay(f'-# {action} <t:{timestamp}:R> • {self.index + 1}/{len(history)} {unit}'))
        if len(history) > 1:
            row = ui.ActionRow()
            for step, emoji in ((-1, E.UI_PREVIOUS), (1, E.UI_NEXT)):
                control = ui.Button(emoji=emoji, style=discord.ButtonStyle.secondary,
                                    disabled=not 0 <= self.index + step < len(history))
                async def navigate(interaction, direction=step):
                    await interaction.response.edit_message(view=SnipeView(ctx, cog, edited, self.index + direction))
                control.callback = navigate
                row.add_item(control)
            children.append(row)
        self.add_item(ui.Container(*children, accent_colour=0xFFFFFF))

    def _history(self):
        storage = self.cog.editsnipes if self.edited else self.cog.snipes
        return storage.get(self.ctx.channel.id, ())

    async def interaction_check(self, interaction):
        allowed = (interaction.user.id == self.ctx.author.id and interaction.channel_id == self.ctx.channel.id
                   and interaction.channel.permissions_for(interaction.user).manage_messages)
        if not allowed:
            await interaction.response.send_message('Manage Messages permission is required.', ephemeral=True)
        return allowed


def mod_done(text: str, reason: str | None = None, dm: bool | None = None) -> ui.LayoutView:
    """Channel wala result: '✅ | user has been ... ' + Reason + DM status (video jaisa)."""
    lines = [f"{E.TICK} · {text}"]
    if reason:
        lines.append(f"{E.ARROW} **Reason:** {reason}")
    if dm is not None:
        lines.append("-# Notified member via DM." if dm else "-# Could not notify member via DM.")
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay("\n".join(lines)), accent_colour=0x93DA6F))
    return view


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


class RoleInfoView(ui.LayoutView):
    def __init__(self, ctx, role, *, expanded=False):
        super().__init__(timeout=600)
        self.ctx, self.role, self.expanded = ctx, role, expanded
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(role.name))
        stamp = discord.utils.format_dt(role.created_at, 'D')
        relative = discord.utils.format_dt(role.created_at, 'R')
        bots = 'members' if role.guild.chunked else 'cached members'
        heading = (f'## {name}\n-# Created {stamp}, {relative}\n'
                   f'**{len(role.members):,}** {bots} · Position `{role.position}`')
        header = ui.TextDisplay(heading)
        if isinstance(role.display_icon, discord.Asset):
            header = ui.Section(header, accessory=ui.Thumbnail(media=str(role.display_icon.url)))
        permissions = [name.replace('_', ' ').title() for name, enabled in role.permissions if enabled]
        summary = f'{len(permissions)} permissions enabled'
        details = ', '.join(permissions) or 'None'
        toggle = ui.Button(emoji=E.UI_COLLAPSE if expanded else E.UI_EXPAND, style=discord.ButtonStyle.secondary)

        async def change(interaction):
            await interaction.response.edit_message(view=RoleInfoView(ctx, role, expanded=not self.expanded),
                                                    allowed_mentions=discord.AllowedMentions.none())

        toggle.callback = change
        text = f'**Permissions**\n-# {summary}' + (f'\n{details}' if expanded else '')
        settings = (f'**Colour** `{role.colour}` · **Position** `{role.position}`\n'
                    f'**Mentionable** {"Yes" if role.mentionable else "No"} · '
                    f'**Displayed separately** {"Yes" if role.hoist else "No"}')
        self.add_item(ui.Container(header, ui.Separator(), ui.TextDisplay(settings), ui.Separator(),
                                   ui.Section(ui.TextDisplay(text), accessory=toggle), ui.Separator(),
                                   ui.TextDisplay(f'-# ID `{role.id}`'),
                                   accent_colour=role.colour if role.colour.value else ACCENT))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id or interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True


class Moderation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.snipes = {}
        self.editsnipes = {}
        self.ghostpings: dict[int, discord.Message] = {}
        self.reactionsnipes = {}
        self.warning_locks = weakref.WeakValueDictionary()
        self.ban_locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS tempbans (guild_id INTEGER, user_id INTEGER, unban_at INTEGER, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS tempban_markers (guild_id INTEGER, user_id INTEGER, marker TEXT NOT NULL, PRIMARY KEY (guild_id, user_id));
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

    async def clear_tempban(self, guild_id, user_id, expected=None):
        async with db.transaction() as conn:
            if expected is None:
                result = await conn.execute('DELETE FROM tempbans WHERE guild_id=? AND user_id=?', (guild_id, user_id))
            else:
                result = await conn.execute('DELETE FROM tempbans WHERE guild_id=? AND user_id=? AND unban_at=?',
                                            (guild_id, user_id, expected))
            if expected is None or result.rowcount:
                await conn.execute('DELETE FROM tempban_markers WHERE guild_id=? AND user_id=?', (guild_id, user_id))

    # ================= TEMPBAN AUTO-UNBAN =================
    @tasks.loop(seconds=30)
    async def unban_loop(self):
        rows = await db.fetchall("SELECT guild_id, user_id, unban_at FROM tempbans WHERE unban_at<=?", int(time.time()))
        for gid, uid, unban_at in rows:
            lock = self.ban_locks.setdefault((gid, uid), asyncio.Lock())
            async with lock:
                current = await db.fetchone('SELECT unban_at FROM tempbans WHERE guild_id=? AND user_id=?', gid, uid)
                if not current or current[0] != unban_at:
                    continue
                guild = self.bot.get_guild(gid)
                if not guild:
                    continue
                marker = await db.fetchone('SELECT marker FROM tempban_markers WHERE guild_id=? AND user_id=?', gid, uid)
                if marker:
                    try:
                        entry = await guild.fetch_ban(discord.Object(id=uid))
                    except discord.NotFound:
                        await self.clear_tempban(gid, uid, unban_at)
                        continue
                    except discord.HTTPException:
                        logging.warning('Could not verify expired tempban for guild %s; will retry.', gid)
                        continue
                    if entry.reason is None:
                        logging.warning('Cannot verify expired tempban for guild %s without a ban reason; will retry.', gid)
                        continue
                    if marker[0] not in entry.reason:
                        logging.info('Ban changed since temporary ban for guild %s; skipping automatic unban.', gid)
                        await self.clear_tempban(gid, uid, unban_at)
                        continue
                try:
                    await guild.unban(discord.Object(id=uid), reason="Tempban expired")
                except discord.NotFound:
                    pass  # Already unbanned.
                except discord.HTTPException:
                    logging.warning('Could not unban expired tempban for guild %s; will retry.', gid)
                    continue
                await self.clear_tempban(gid, uid, unban_at)

    @unban_loop.before_loop
    async def before_unban(self):
        await self.bot.wait_until_ready()

    # ================= BASIC MODERATION =================
    @commands.command(name="kick", extras={"perm": "Kick Members", "usage": "kick <member> [reason]", "example": "kick @user some text", "capture_usage": True, "missing_names": {"user": "member"}})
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

    @commands.command(name="ban", extras={"perm": "Ban Members", "usage": "ban <@user> [reason] [--time <duration>]",
                                          "example": "ban @user some text", "flags": {"--time <duration>": "Unban automatically after this duration (e.g. 7d)."}})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def ban(self, ctx, user: discord.User, *, reason: str = "No reason provided"):
        """Ban a user from the server with an optional reason."""
        lock = self.ban_locks.setdefault((ctx.guild.id, user.id), asyncio.Lock())
        async with lock:
            return await self._ban(ctx, user, reason)

    async def _ban(self, ctx, user, reason):
        flag = re.search(r'(?<!\S)--time(?:=|\s+)(\S+)(?=\s|$)', reason)
        markers = re.findall(r'(?<!\S)--time(?==|\s|$)', reason)
        if markers and (not flag or len(markers) != 1):
            return await ctx.send(view=error('Use `--time <duration>`, for example `--time 7d`.'))
        seconds = timeparse.parse(flag.group(1)) if flag else None
        if flag and (not seconds or seconds > 10 * 365 * 86400):
            return await ctx.send(view=error('Choose a valid duration between 1 second and 10 years.'))
        if flag:
            reason = (reason[:flag.start()] + reason[flag.end():]).strip() or 'No reason provided'
        member = ctx.guild.get_member(user.id)
        if member and (msg := can_act(ctx, member)):
            return await ctx.send(view=error(msg))
        sent = await dm(user, f"You have been banned from **{ctx.guild.name}**.\n**Reason:** {reason}") if member else None
        audit_reason = f"{ctx.author} | {reason}"
        marker = f"[liability-timed:{uuid.uuid4().hex}]" if flag else None
        if marker:
            audit_reason = f'{audit_reason[:511 - len(marker)]} {marker}'
        await ctx.guild.ban(user, reason=audit_reason, delete_message_days=0)
        await self.record_case(ctx, 'ban', user, reason)
        if flag:
            try:
                async with db.transaction() as conn:
                    await conn.execute('INSERT OR REPLACE INTO tempbans VALUES (?, ?, ?)',
                                       (ctx.guild.id, user.id, int(time.time() + seconds)))
                    await conn.execute('INSERT OR REPLACE INTO tempban_markers VALUES (?, ?, ?)',
                                       (ctx.guild.id, user.id, marker))
            except Exception:
                logging.exception('Could not schedule automatic unban')
                return await ctx.send(view=error('The ban succeeded, but automatic unban could not be scheduled.'))
        else:
            try:
                await self.clear_tempban(ctx.guild.id, user.id)
            except Exception:
                logging.exception('Could not clear previous temporary ban')
                return await ctx.send(view=error('The ban succeeded, but a previous automatic unban could not be cleared.'))
        duration = f' for **{flag.group(1)}**' if flag else ''
        await ctx.send(view=mod_done(f"**{user.name}** has been banned{duration}.", reason, sent))

    @commands.command(name="unban", extras={"perm": "Ban Members", "usage": "unban <user_id> [reason]"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def unban(self, ctx, user: discord.User, *, reason: str = "No reason provided"):
        """Unban a user using their ID."""
        lock = self.ban_locks.setdefault((ctx.guild.id, user.id), asyncio.Lock())
        async with lock:
            return await self._unban(ctx, user, reason)

    async def _unban(self, ctx, user, reason):
        try:
            await ctx.guild.unban(user, reason=f"{ctx.author} | {reason}")
        except discord.NotFound:
            return await ctx.send(view=error(f"**{user.name}** is not banned."))
        await self.clear_tempban(ctx.guild.id, user.id)
        await self.record_case(ctx, 'unban', user, reason)
        await ctx.send(view=mod_done(f"**{user.name}** has been unbanned.", reason))

    @commands.command(name="tempban", extras={"perm": "Ban Members", "usage": "tempban <@user> [time]\n[reason]"})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def tempban(self, ctx, user: discord.Member, *, time_and_reason: str = None):
        """Ban a user for a set duration with an optional reason for the moderation."""
        lock = self.ban_locks.setdefault((ctx.guild.id, user.id), asyncio.Lock())
        async with lock:
            return await self._tempban(ctx, user, time_and_reason)

    async def _tempban(self, ctx, user, time_and_reason):
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        label, secs, reason = split_time_reason(time_and_reason)
        if not secs:
            label, secs = "1d", 86400
        reason = reason or "No reason provided"
        sent = await dm(user, f"You have been temporarily banned from **{ctx.guild.name}** for **{label}**.\n"
                              f"**Reason:** {reason}\nYou will be automatically unbanned after the duration expires.")
        await ctx.guild.ban(user, reason=f"{ctx.author} | Tempban {label} | {reason}", delete_message_days=0)
        async with db.transaction() as conn:
            await conn.execute("INSERT OR REPLACE INTO tempbans VALUES (?, ?, ?)", (ctx.guild.id, user.id, int(time.time() + secs)))
            await conn.execute('DELETE FROM tempban_markers WHERE guild_id=? AND user_id=?', (ctx.guild.id, user.id))
        await self.record_case(ctx, 'tempban', user, f'{label} — {reason}')
        await ctx.send(view=mod_done(f"**{user.name}** has been temporarily banned for **{label}**.", reason, sent))

    @commands.command(name="softban", extras={"perm": "Ban Members", "usage": "softban <user> [reason]", "example": "softban @user some text", "capture_usage": True})
    @commands.has_permissions(ban_members=True)
    @commands.bot_has_permissions(ban_members=True)
    async def softban(self, ctx, user: discord.Member, *, reason: str = "No reason provided"):
        """Ban and instantly unban a member to delete their recent messages."""
        lock = self.ban_locks.setdefault((ctx.guild.id, user.id), asyncio.Lock())
        async with lock:
            return await self._softban(ctx, user, reason)

    async def _softban(self, ctx, user, reason):
        if msg := can_act(ctx, user):
            return await ctx.send(view=error(msg))
        sent = await dm(user, f"You have been softbanned from **{ctx.guild.name}**.\n"
                              f"**Reason:** {reason} You may rejoin with a valid invite.")
        await ctx.guild.ban(user, reason=f"{ctx.author} | Softban | {reason}", delete_message_days=7)
        await ctx.guild.unban(user, reason="Softban")
        await self.clear_tempban(ctx.guild.id, user.id)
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

    @commands.command(name="warnings", aliases=["warns"], extras={"perm": "Moderate Members", "usage": "warnings [@user]"})
    @commands.has_permissions(moderate_members=True)
    async def warnings(self, ctx, user: discord.Member = None):
        """View a member's warnings."""
        user = user or ctx.author
        rows = await db.fetchall("SELECT id, mod_id, reason, created FROM warnings WHERE guild_id=? AND user_id=? ORDER BY created,id",
                                 ctx.guild.id, user.id)
        if not rows:
            name = discord.utils.escape_mentions(discord.utils.escape_markdown(user.display_name))
            username = discord.utils.escape_mentions(discord.utils.escape_markdown(user.name))
            return await ctx.send(view=box(ui.TextDisplay(f'{E.UI_WARNING} <@{ctx.author.id}> · **{name} (@{username})** has no warnings.')),
                                  allowed_mentions=discord.AllowedMentions.none())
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

    @commands.command(name="snipe", aliases=["s"], extras={"perm": "Manage Messages"})
    @commands.has_permissions(manage_messages=True)
    async def snipe(self, ctx):
        """Show the last deleted message in this channel."""
        if not self.snipes.get(ctx.channel.id):
            return await ctx.send(view=error("There is nothing to snipe."))
        await ctx.send(view=SnipeView(ctx, self), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="editsnipe", aliases=["esnipe", "es"], extras={"perm": "Manage Messages"})
    @commands.has_permissions(manage_messages=True)
    async def editsnipe(self, ctx):
        """Show the last edited message in this channel."""
        if not self.editsnipes.get(ctx.channel.id):
            return await ctx.send(view=error("There is nothing to snipe."))
        await ctx.send(view=SnipeView(ctx, self, edited=True), allowed_mentions=discord.AllowedMentions.none())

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
        self.snipes.setdefault(m.channel.id, deque(maxlen=SNIPE_LIMIT)).appendleft((m, int(time.time())))
        if m.mentions or m.role_mentions:
            self.ghostpings[m.channel.id] = m

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if before.author.bot or not before.guild or before.content == after.content:
            return
        self.editsnipes.setdefault(before.channel.id, deque(maxlen=SNIPE_LIMIT)).appendleft((before, after, int(time.time())))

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
    async def slowmode(self, ctx, duration: str = None):
        """Set slowmode for this channel (e.g. 10s, 1m, off)."""
        if duration is None:
            return await ctx.send(view=error('Please specify a duration for the slowmode.'))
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
        colour = str(role.colour).upper() if role.colour.value else 'none'
        text = (f'### {role.mention}\n**Color** `{colour}`\n'
                f'**Position** `{role.position}` of `{len(ctx.guild.roles)}`\n'
                f'**Created** {discord.utils.format_dt(role.created_at, "D")} — '
                f'{discord.utils.format_dt(role.created_at, "R")}')
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.TextDisplay(text), ui.Separator(), ui.TextDisplay(f'-# ID `{role.id}`'),
                                   accent_colour=role.colour if role.colour.value else ACCENT))
        await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="roledetails", extras={"perm": "None", "usage": "roledetails <@role>"})
    async def roledetails(self, ctx, *, role: discord.Role):
        """View the detailed role card and expand its permissions."""
        await ctx.send(view=RoleInfoView(ctx, role), allowed_mentions=discord.AllowedMentions.none())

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
