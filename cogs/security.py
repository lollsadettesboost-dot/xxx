import asyncio
import logging
import time
import weakref
from collections import OrderedDict, deque
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.checks import owner_or_extraowner, server_owner, is_extraowner
from utils.ui import success, error, sep, box
from utils.restoreguard import referenced_files, referenced_tables

A = discord.AuditLogAction
# event -> audit log action jo check hoga
PROTECTIONS = {
    "Anti Ban": A.ban, "Anti Kick": A.kick, "Anti Unban": A.unban, "Anti Bot Add": A.bot_add,
    "Anti Channel Create": A.channel_create, "Anti Channel Delete": A.channel_delete,
    "Anti Channel Update": A.channel_update, "Anti Role Create": A.role_create,
    "Anti Role Delete": A.role_delete, "Anti Role Update": A.role_update,
    "Anti Webhook Create": A.webhook_create, "Anti Webhook Delete": A.webhook_delete, "Anti Guild Update": A.guild_update,
    "Anti Emoji Delete": A.emoji_delete, "Anti Everyone Ping": None,
}
NOT_CONFIGURED = "Antinuke is not configured. Run `antinuke enable` first."
SOURCE_MODULES = ('ban', 'kick', 'channelDelete', 'channelCreate', 'roleDelete', 'roleCreate', 'webhook',
                  'dangerousRole', 'botAdd', 'prune', 'everyoneMention', 'guildUpdate', 'integrationUpdate')
EXTRA_MODULES = ('dangerousRole', 'prune', 'integrationUpdate')
SOURCE_NOTE = ('New settings take effect when saved. Previously informational settings remain inactive until saved again. '
               'Dangerous-role, prune and integration monitoring are optional and off by default.')
ACTION_MODULES = {
    A.ban: 'ban', A.kick: 'kick', A.channel_delete: 'channelDelete', A.channel_create: 'channelCreate',
    A.role_delete: 'roleDelete', A.role_create: 'roleCreate', A.webhook_create: 'webhook',
    A.webhook_delete: 'webhook', A.bot_add: 'botAdd', A.guild_update: 'guildUpdate',
}


async def antinuke_row(guild_id):
    return await db.fetchone("SELECT enabled, punishment FROM antinuke WHERE guild_id=?", guild_id)


async def is_whitelisted(guild_id, user_id):
    return bool(await db.fetchone("SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?", guild_id, user_id))


class PunishmentSelect(ui.Select):
    def __init__(self, author_id):
        self.author_id = author_id
        super().__init__(placeholder="Choose punishment...", options=[
            discord.SelectOption(label="Warn", value="warn", description="Log an alert without taking action"),
            discord.SelectOption(label="Ban", value="ban", description="Ban the nuker"),
            discord.SelectOption(label="Kick", value="kick", description="Kick the nuker"),
            discord.SelectOption(label="Strip Roles", value="strip", description="Remove all roles from the nuker"),
        ])

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
        if not interaction.guild or (interaction.user.id != interaction.guild.owner_id and
                                     not await is_extraowner(interaction.guild_id, interaction.user.id)):
            return await interaction.response.send_message(view=error("Only the server owner or an extra owner can do that."), ephemeral=True)
        await db.execute("UPDATE antinuke SET punishment=? WHERE guild_id=?", self.values[0], interaction.guild_id)
        await interaction.response.send_message(view=success(f"Punishment set to **{self.values[0]}**."), ephemeral=True)


class ExtraownerSelect(ui.Select):
    def __init__(self, author_id, guild, ids):
        self.author_id = author_id
        opts = []
        for uid in ids[:25]:
            m = guild.get_member(uid)
            opts.append(discord.SelectOption(label=m.name if m else str(uid), value=str(uid), description="Remove extra owner"))
        super().__init__(placeholder="Select extra owner to remove...", options=opts)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
        await db.execute("DELETE FROM extraowners WHERE guild_id=? AND user_id=?", interaction.guild_id, int(self.values[0]))
        await interaction.response.send_message(view=success(f"Removed <@{self.values[0]}> from extra owners."), ephemeral=True)


def row_of(item):
    r = ui.ActionRow()
    r.add_item(item)
    return r


class Security(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.recovery_locks = weakref.WeakValueDictionary()
        self.actions = OrderedDict()
        self.seen_actions = OrderedDict()
        self.action_lock = asyncio.Lock()
        self.audit_locks = weakref.WeakValueDictionary()
        self.audit_results = OrderedDict()

    async def cog_load(self):
        await db.conn.executescript('''
          CREATE TABLE IF NOT EXISTS antinuke_source_options (guild_id INTEGER PRIMARY KEY, threshold INTEGER, recovery INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS antinuke_source_modules (guild_id INTEGER, name TEXT, enabled INTEGER, PRIMARY KEY(guild_id,name));
          CREATE TABLE IF NOT EXISTS antinuke_runtime_threshold (guild_id INTEGER PRIMARY KEY, count INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS antinuke_runtime_modules (guild_id INTEGER NOT NULL, name TEXT NOT NULL, enabled INTEGER NOT NULL, PRIMARY KEY(guild_id,name));
        ''')
        await db.conn.commit()

    # ---------------- antinuke ----------------
    @commands.group(name="antinuke", invoke_without_command=True, extras={"perm": "Server Owner / Extra Owner"}, case_insensitive=True)
    @commands.guild_only()
    async def antinuke(self, ctx):
        """Protect your server from nukers, malicious bots and mass pings."""
        await ctx.invoke(self.bot.get_command("help"), command="antinuke")

    @antinuke.command(name="enable", aliases=['on'], extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    async def an_enable(self, ctx):
        """Enable antinuke protection for this server."""
        await db.execute("INSERT INTO antinuke (guild_id, enabled) VALUES (?, 1) "
                         "ON CONFLICT(guild_id) DO UPDATE SET enabled=1", ctx.guild.id)
        lines = "\n".join(f"{E.TICK} {p}" for p in PROTECTIONS)
        await ctx.send(view=box(ui.TextDisplay(f"### {E.CATEGORY['Security']} Antinuke Enabled\n"
                                               f"Your server is now protected.\n\n{lines}")))

    @antinuke.command(name="disable", aliases=['off'], extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    async def an_disable(self, ctx):
        """Disable antinuke protection."""
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        await db.execute("UPDATE antinuke SET enabled=0 WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success("Antinuke has been **disabled**."))

    @antinuke.command(name="config", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    async def an_config(self, ctx):
        """Configure the antinuke punishment."""
        row = await antinuke_row(ctx.guild.id)
        if not row:
            return await ctx.send(view=error(NOT_CONFIGURED))
        view = ui.LayoutView(timeout=120)
        view.add_item(ui.Container(
            ui.TextDisplay(f"### Antinuke Config\nCurrent punishment: **{row[1]}**"),
            sep(), row_of(PunishmentSelect(ctx.author.id)),
        ))
        await ctx.send(view=view)

    @antinuke.command(name='punishment')
    @owner_or_extraowner()
    async def an_punishment(self, ctx, punishment: str):
        """Set the existing AntiNuke punishment."""
        punishment = punishment.lower()
        if punishment not in ('warn', 'ban', 'kick', 'strip'):
            return await ctx.send(view=error('Choose warn, ban, kick or strip.'))
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        await db.execute('UPDATE antinuke SET punishment=? WHERE guild_id=?', punishment, ctx.guild.id)
        await ctx.send(view=success(f'AntiNuke punishment set to **{punishment}**.'))

    @antinuke.command(name='threshold')
    @owner_or_extraowner()
    async def an_threshold(self, ctx, count: int):
        """Set the number of actions within ten seconds before punishment."""
        if not 1 <= count <= 1000000:
            return await ctx.send(view=error('Choose a positive threshold up to 1,000,000.'))
        await db.execute('INSERT INTO antinuke_source_options (guild_id,threshold) VALUES (?,?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET threshold=excluded.threshold', ctx.guild.id, count)
        await db.execute('INSERT OR REPLACE INTO antinuke_runtime_threshold VALUES (?,?)', ctx.guild.id, count)
        await ctx.send(view=success(f'Threshold set to **{count}** actions in 10 seconds. {SOURCE_NOTE}'))

    @antinuke.command(name='module')
    @owner_or_extraowner()
    async def an_module(self, ctx, name: str, state: str):
        """Enable or disable an AntiNuke monitor."""
        name = next((module for module in SOURCE_MODULES if module.casefold() == name.casefold()), None)
        if not name or state.lower() not in ('on', 'off'):
            return await ctx.send(view=error('Choose a listed module and on or off.'))
        enabled = state.lower() == 'on'
        if enabled and name in EXTRA_MODULES and (not ctx.guild.me or not ctx.guild.me.guild_permissions.view_audit_log):
            return await ctx.send(view=error('I need View Audit Log to monitor that module.'))
        await db.execute('INSERT INTO antinuke_source_modules VALUES (?,?,?) '
                         'ON CONFLICT(guild_id,name) DO UPDATE SET enabled=excluded.enabled', ctx.guild.id, name, int(enabled))
        await db.execute('INSERT OR REPLACE INTO antinuke_runtime_modules VALUES (?,?,?)', ctx.guild.id, name, int(enabled))
        detail = f'**{name}** monitoring is **{state.lower()}**.'
        await ctx.send(view=success(f'{detail} {SOURCE_NOTE}'))

    @antinuke.command(name='modules')
    @owner_or_extraowner()
    async def an_modules(self, ctx):
        rows = await db.fetchall('SELECT name,enabled FROM antinuke_runtime_modules WHERE guild_id=?', ctx.guild.id)
        preferences = dict(rows)
        for name, enabled in await db.fetchall('SELECT name,enabled FROM antinuke_source_modules WHERE guild_id=?', ctx.guild.id):
            if name in EXTRA_MODULES and name not in preferences:
                preferences[name] = enabled
        lines = [f'`{name}` — {"on" if preferences.get(name, 0 if name in EXTRA_MODULES else 1) else "off"}' for name in SOURCE_MODULES]
        await ctx.send(view=box(ui.TextDisplay('### AntiNuke Modules\n' + '\n'.join(lines) + '\n-# ' + SOURCE_NOTE)))

    @antinuke.command(name='recovery')
    @owner_or_extraowner()
    async def an_recovery(self, ctx, state: str):
        """Enable or disable recovery after unauthorized changes."""
        state = state.lower()
        if state not in ('on', 'off'):
            return await ctx.send(view=error('Choose on or off.'))
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        if state == 'on' and (not ctx.guild.me or not ctx.guild.me.guild_permissions.view_audit_log):
            return await ctx.send(view=error('I need View Audit Log for automatic recovery.'))
        await db.execute('INSERT INTO antinuke_source_options (guild_id,recovery) VALUES (?,?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET recovery=excluded.recovery', ctx.guild.id, int(state == 'on'))
        text = f'AntiNuke recovery is **{state}**.'
        if state == 'on':
            text += (' Unauthorized creations may be removed and deletions may be recreated with new IDs. '
                     'Recovery skips resources referenced by bot settings; message history and role memberships cannot be restored.')
        await ctx.send(view=success(text))

    @antinuke.command(name='whitelist')
    @owner_or_extraowner()
    async def an_whitelist(self, ctx, user: discord.User):
        await self.wl_add.callback(self, ctx, user)

    @antinuke.command(name='unwhitelist')
    @owner_or_extraowner()
    async def an_unwhitelist(self, ctx, user: discord.User):
        await self.wl_remove.callback(self, ctx, user)

    @antinuke.group(name='extraowner', aliases=['extraowners'], invoke_without_command=True, case_insensitive=True)
    @server_owner()
    async def an_extraowner(self, ctx):
        """Manage extra owners using the existing server-owner policy."""
        await self.eo_manage.callback(self, ctx)

    @an_extraowner.command(name='list')
    @server_owner()
    async def an_extraowner_list(self, ctx):
        await self.eo_manage.callback(self, ctx)

    @an_extraowner.command(name='add')
    @server_owner()
    async def an_extraowner_add(self, ctx, user: discord.Member):
        await self.eo_add.callback(self, ctx, user)

    @an_extraowner.command(name='remove')
    @server_owner()
    async def an_extraowner_remove(self, ctx, user: discord.User):
        await self.eo_remove.callback(self, ctx, user)

    @antinuke.command(name="status", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    async def an_status(self, ctx):
        """View antinuke status."""
        row = await antinuke_row(ctx.guild.id)
        if not row:
            return await ctx.send(view=error(NOT_CONFIGURED))
        wl = await db.fetchone("SELECT COUNT(*) FROM whitelist WHERE guild_id=?", ctx.guild.id)
        eo = await db.fetchone("SELECT COUNT(*) FROM extraowners WHERE guild_id=?", ctx.guild.id)
        state = f"{E.TICK} Enabled" if row[0] else f"{E.CROSS} Disabled"
        await ctx.send(view=box(ui.TextDisplay(
            f"### Antinuke Status\n**Status:** {state}\n**Punishment:** {row[1]}\n"
            f"**Whitelisted:** {wl[0]}\n**Extra Owners:** {eo[0]}")))

    @antinuke.command(name="reset", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    async def an_reset(self, ctx):
        """Reset all antinuke settings."""
        for t in ("antinuke", "whitelist", "antinuke_source_options", "antinuke_source_modules", "antinuke_runtime_threshold", "antinuke_runtime_modules"):
            await db.execute(f"DELETE FROM {t} WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success("Antinuke settings have been **reset**."))

    # ---------------- whitelist ----------------
    @commands.group(name="whitelist", aliases=["wl"], invoke_without_command=True, extras={"perm": "Server Owner / Extra Owner"}, case_insensitive=True)
    @owner_or_extraowner()
    async def whitelist(self, ctx):
        """View whitelisted users."""
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        rows = await db.fetchall("SELECT user_id FROM whitelist WHERE guild_id=?", ctx.guild.id)
        body = "\n".join(f"`{i}.` <@{r[0]}>" for i, r in enumerate(rows, 1)) or "No users are whitelisted."
        await ctx.send(view=box(ui.TextDisplay(f"### Whitelisted Users\n{body}")))

    @whitelist.command(name="add", extras={"perm": "Server Owner / Extra Owner", "usage": "whitelist add <@user>"})
    @owner_or_extraowner()
    async def wl_add(self, ctx, user: discord.User):
        """Whitelist a user so antinuke ignores them."""
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        await db.execute("INSERT OR IGNORE INTO whitelist VALUES (?, ?)", ctx.guild.id, user.id)
        await ctx.send(view=success(f"**{user.name}** has been whitelisted."))

    @whitelist.command(name="remove", extras={"perm": "Server Owner / Extra Owner", "usage": "whitelist remove <@user>"})
    @owner_or_extraowner()
    async def wl_remove(self, ctx, user: discord.User):
        """Remove a user from the whitelist."""
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        await db.execute("DELETE FROM whitelist WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        await ctx.send(view=success(f"**{user.name}** has been removed from the whitelist."))

    async def risk_whitelist_change(self, ctx, target, add):
        cog = self.bot.get_cog('RiskSecurity')
        if not cog:
            return await ctx.send(view=error('Risk monitoring is unavailable.'))
        await cog.set_exemption(ctx, target, add)

    @whitelist.command(name='add_user', aliases=['add-user'])
    @commands.has_guild_permissions(administrator=True)
    async def risk_add_user(self, ctx, user: discord.User):
        """Exempt a user from the separate risky-role monitor."""
        await self.risk_whitelist_change(ctx, user, True)

    @whitelist.command(name='remove_user', aliases=['remove-user'])
    @commands.has_guild_permissions(administrator=True)
    async def risk_remove_user(self, ctx, user: discord.User):
        await self.risk_whitelist_change(ctx, user, False)

    @whitelist.command(name='add_role', aliases=['add-role'])
    @commands.has_guild_permissions(administrator=True)
    async def risk_add_role(self, ctx, role: discord.Role):
        """Exempt members already holding a role from the risky-role monitor."""
        await self.risk_whitelist_change(ctx, role, True)

    @whitelist.command(name='remove_role', aliases=['remove-role'])
    @commands.has_guild_permissions(administrator=True)
    async def risk_remove_role(self, ctx, role: discord.Role):
        await self.risk_whitelist_change(ctx, role, False)

    async def risk_whitelist_view(self, ctx, kind):
        rows = await db.fetchall('SELECT target_id FROM risk_exemptions WHERE guild_id=? AND kind=? ORDER BY target_id', ctx.guild.id, kind)
        mark = '@&' if kind == 'role' else '@'
        text = '\n'.join(f'<{mark}{row[0]}>' for row in rows) or 'None.'
        await ctx.send(view=box(ui.TextDisplay(f'### Risk Monitor Exemptions\n{text[:3000]}\n-# These do not change the AntiNuke whitelist.')),
                       allowed_mentions=discord.AllowedMentions.none())

    @whitelist.command(name='view_users', aliases=['view-users'])
    @commands.has_guild_permissions(administrator=True)
    async def risk_view_users(self, ctx):
        await self.risk_whitelist_view(ctx, 'user')

    @whitelist.command(name='view_roles', aliases=['view-roles'])
    @commands.has_guild_permissions(administrator=True)
    async def risk_view_roles(self, ctx):
        await self.risk_whitelist_view(ctx, 'role')

    async def filter_channel_change(self, ctx, channel, action):
        cog = self.bot.get_cog('SourceFilter')
        if not cog:
            return await ctx.send(view=error('Source filters are unavailable.'))
        await cog.exempt(ctx, action, str(channel.id))

    @whitelist.command(name='add_channel', aliases=['add-channel'])
    @commands.has_guild_permissions(administrator=True)
    async def filter_add_channel(self, ctx, channel: discord.TextChannel):
        """Exempt a channel from the optional source filters."""
        await self.filter_channel_change(ctx, channel, 'add')

    @whitelist.command(name='remove_channel', aliases=['remove-channel'])
    @commands.has_guild_permissions(administrator=True)
    async def filter_remove_channel(self, ctx, channel: discord.TextChannel):
        await self.filter_channel_change(ctx, channel, 'remove')

    @whitelist.command(name='view_channels', aliases=['view-channels'])
    @commands.has_guild_permissions(administrator=True)
    async def filter_view_channels(self, ctx):
        cog = self.bot.get_cog('SourceFilter')
        if not cog:
            return await ctx.send(view=error('Source filters are unavailable.'))
        channels = cog.config(ctx.guild.id)['channels']
        text = '\n'.join(f'<#{channel_id}>' for channel_id in channels) or 'None.'
        await ctx.send(view=box(ui.TextDisplay(f'### Source Filter Exemptions\n{text[:3000]}\n-# Existing AutoMod settings are separate.')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="whitelistcheck", extras={"perm": "Server Owner / Extra Owner"})
    @commands.guild_only()
    @owner_or_extraowner()
    async def whitelistcheck(self, ctx):
        """View the existing AntiNuke user whitelist."""
        await Security.whitelist.callback(self, ctx)

    # ---------------- extraowner ----------------
    @commands.group(name="extraowner", invoke_without_command=True, extras={"perm": "Server Owner"}, case_insensitive=True)
    @server_owner()
    async def extraowner(self, ctx):
        """Manage extra owners who can configure antinuke."""
        await ctx.invoke(self.bot.get_command("help"), command="extraowner")

    @extraowner.command(name="add", extras={"perm": "Server Owner", "usage": "extraowner add <@user>"})
    @server_owner()
    async def eo_add(self, ctx, user: discord.Member):
        """Add an extra owner."""
        await db.execute("INSERT OR IGNORE INTO extraowners VALUES (?, ?)", ctx.guild.id, user.id)
        await ctx.send(view=success(f"**{user.name}** is now an extra owner."))

    @extraowner.command(name="remove", extras={"perm": "Server Owner", "usage": "extraowner remove <@user>"})
    @server_owner()
    async def eo_remove(self, ctx, user: discord.User):
        """Remove an extra owner."""
        await db.execute("DELETE FROM extraowners WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        await ctx.send(view=success(f"**{user.name}** is no longer an extra owner."))

    @extraowner.command(name="manage", extras={"perm": "Server Owner"})
    @server_owner()
    async def eo_manage(self, ctx):
        """View and remove extra owners."""
        ids = [r[0] for r in await db.fetchall("SELECT user_id FROM extraowners WHERE guild_id=?", ctx.guild.id)]
        if not ids:
            return await ctx.send(view=error("This server has no extra owners."))
        view = ui.LayoutView(timeout=120)
        view.add_item(ui.Container(
            ui.TextDisplay("### Extra Owners\n" + "\n".join(f"`{i}.` <@{u}>" for i, u in enumerate(ids, 1))),
            sep(), row_of(ExtraownerSelect(ctx.author.id, ctx.guild, ids)),
        ))
        await ctx.send(view=view)

    @extraowner.command(name="reset", extras={"perm": "Server Owner"})
    @server_owner()
    async def eo_reset(self, ctx):
        """Remove all extra owners."""
        await db.execute("DELETE FROM extraowners WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success("All extra owners have been removed."))

    # ---------------- protection engine ----------------
    async def is_trusted(self, guild: discord.Guild, user_id: int) -> bool:
        return (user_id in (guild.owner_id, self.bot.user.id)
                or await is_whitelisted(guild.id, user_id)
                or await is_extraowner(guild.id, user_id))

    async def punish(self, guild: discord.Guild, user_id: int, reason: str, how: str):
        if how == "warn":
            logging.warning("AntiNuke alert in guild %s for user %s: %s", guild.id, user_id, reason)
            cog = self.bot.get_cog("Logging")
            config = await cog.cfg(guild.id) if cog else None
            channel = config and config.get("enabled") and guild.get_channel(config.get("mod"))
            if channel:
                try:
                    await channel.send(view=box(ui.TextDisplay(f"### AntiNuke alert\n<@{user_id}> · {reason}")),
                                       allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass
            return
        member = guild.get_member(user_id)
        try:
            if how == "kick" and member:
                await member.kick(reason=reason)
            elif how == "strip" and member:
                await member.edit(roles=[r for r in member.roles if r.managed or r.is_default()], reason=reason)
            else:
                await guild.ban(discord.Object(id=user_id), reason=reason, delete_message_days=0)
        except discord.HTTPException:
            pass

    async def module_enabled(self, guild_id, module):
        option = await db.fetchone('SELECT enabled FROM antinuke_runtime_modules WHERE guild_id=? AND name=?', guild_id, module)
        if option is not None:
            return bool(option[0])
        if module in EXTRA_MODULES:
            option = await db.fetchone('SELECT enabled FROM antinuke_source_modules WHERE guild_id=? AND name=?', guild_id, module)
            return bool(option and option[0])
        return True

    async def should_trigger(self, guild_id, actor_id, module, event_id=None):
        if not await self.module_enabled(guild_id, module):
            return False
        threshold = await db.fetchone('SELECT count FROM antinuke_runtime_threshold WHERE guild_id=?', guild_id)
        count = 1 if module in ('webhook', 'botAdd', 'prune', 'everyoneMention') else (threshold[0] if threshold else 1)
        async with self.action_lock:
            now = time.monotonic()
            if event_id is not None:
                if (guild_id, event_id) in self.seen_actions:
                    return False
                self.seen_actions[guild_id, event_id] = now
                while len(self.seen_actions) > 10000:
                    self.seen_actions.popitem(last=False)
            key = (guild_id, actor_id, module)
            timestamps = self.actions.setdefault(key, deque())
            while timestamps and now - timestamps[0] >= 10:
                timestamps.popleft()
            timestamps.append(now)
            self.actions.move_to_end(key)
            while len(self.actions) > 10000:
                self.actions.popitem(last=False)
            return len(timestamps) >= count

    async def handle(self, guild: discord.Guild, action: discord.AuditLogAction, name: str, entry=None):
        row = await antinuke_row(guild.id)
        if not row or not row[0]:
            return False
        try:
            if entry is None:
                async for candidate in guild.audit_logs(limit=1, action=action):
                    entry = candidate
                    break
            if (not entry or not self.recent_entry(entry) or not entry.user or
                    await self.is_trusted(guild, entry.user.id)):
                return False
            event_id = getattr(entry, 'id', None)
            key = (guild.id, event_id) if event_id is not None else (guild.id, id(entry))
            lock = self.audit_locks.setdefault(key, asyncio.Lock())
            async with lock:
                if event_id is not None and key in self.audit_results:
                    return self.audit_results[key]
                module = ACTION_MODULES.get(action)
                triggered = not module or await self.should_trigger(guild.id, entry.user.id, module, event_id)
                if event_id is not None:
                    self.audit_results[key] = triggered
                    while len(self.audit_results) > 10000:
                        self.audit_results.popitem(last=False)
                if not triggered:
                    return False
                await self.punish(guild, entry.user.id, f"{self.bot.user.name} Antinuke | {name}", row[1])
                if row[1] != "warn" and action == A.bot_add and entry.target:
                    await self.punish(guild, entry.target.id, f"{self.bot.user.name} Antinuke | Unauthorized bot", "ban")
                return True
        except discord.Forbidden:
            return False

    async def recovery_enabled(self, guild_id):
        row = await antinuke_row(guild_id)
        settings = await db.fetchone('SELECT recovery FROM antinuke_source_options WHERE guild_id=?', guild_id)
        return bool(row and row[0] and row[1] != "warn" and settings and settings[0])

    async def extra_module_enabled(self, guild_id, name):
        row = await antinuke_row(guild_id)
        return bool(row and row[0] and await self.module_enabled(guild_id, name))

    @staticmethod
    def recent_entry(entry):
        age = (discord.utils.utcnow() - entry.created_at).total_seconds()
        return -5 <= age <= 30

    async def monitor_extra_audit(self, entry):
        module = ('prune' if entry.action == A.member_prune else 'integrationUpdate')
        guild = entry.guild
        if (not entry.user or not self.recent_entry(entry) or not await self.extra_module_enabled(guild.id, module)
                or await self.is_trusted(guild, entry.user.id)):
            return
        row = await antinuke_row(guild.id)
        if row and row[0] and await self.should_trigger(guild.id, entry.user.id, module, getattr(entry, 'id', None)):
            await self.punish(guild, entry.user.id, f'AntiNuke | {module}', row[1])
            await self.recovery_notice(guild, f'AntiNuke detected an unauthorized {module} action.')

    async def monitor_dangerous_role(self, before, after):
        guild = after.guild
        old_ids = {role.id for role in before.roles}
        added = [role for role in after.roles if role.id not in old_ids and
                 (role.permissions.administrator or role.permissions.ban_members or role.permissions.manage_guild)]
        if not added or not await self.extra_module_enabled(guild.id, 'dangerousRole'):
            return
        lock = self.recovery_locks.setdefault((guild.id, after.id, 'member_role'), asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            try:
                actor = None
                for attempt in range(3):
                    async for entry in guild.audit_logs(limit=5, action=A.member_role_update):
                        changed = getattr(entry.after, 'roles', None)
                        if (entry.target and entry.target.id == after.id and entry.user and self.recent_entry(entry) and
                                changed is not None and any(role.id in {item.id for item in changed} for role in added)):
                            actor = entry.user
                            break
                    if actor:
                        break
                    if attempt < 2:
                        await asyncio.sleep(1)
                if (not actor or await self.is_trusted(guild, actor.id) or
                        not await self.extra_module_enabled(guild.id, 'dangerousRole')):
                    return
                if not await self.should_trigger(guild.id, actor.id, 'dangerousRole', getattr(entry, 'id', None)):
                    return
                removed = False
                if await self.recovery_enabled(guild.id):
                    removable = [role for role in added if not role.managed and role < guild.me.top_role]
                    if removable and after.id != guild.owner_id and after.top_role < guild.me.top_role:
                        try:
                            await after.remove_roles(*removable, reason='AntiNuke recovery')
                            removed = len(removable) == len(added)
                        except discord.HTTPException:
                            pass
                row = await antinuke_row(guild.id)
                if row and row[0] and await self.extra_module_enabled(guild.id, 'dangerousRole'):
                    await self.punish(guild, actor.id, 'AntiNuke | dangerous role granted', row[1])
                    await self.recovery_notice(guild, 'AntiNuke detected an unauthorized dangerous-role grant.' +
                                               (' Added roles were removed.' if removed else ' Check the member’s roles.'))
            except (discord.HTTPException, asyncio.TimeoutError):
                logging.exception('AntiNuke could not verify a dangerous-role grant')

    async def recovery_safe(self, guild, target_id):
        try:
            references = await referenced_tables(db.DB_PATH, guild.id, {target_id})
            references |= referenced_files('data', guild.id, {target_id})
            return not references
        except Exception:
            logging.exception('Could not check references before AntiNuke recovery')
            return False

    async def recovery_notice(self, guild, text):
        try:
            owner = guild.owner or await guild.fetch_member(guild.owner_id)
            await owner.send(text, allowed_mentions=discord.AllowedMentions.none())
        except (discord.HTTPException, asyncio.TimeoutError):
            logging.warning('Could not notify the server owner about AntiNuke recovery')

    async def recover_created(self, entry):
        guild, target = entry.guild, entry.target
        if (not target or not entry.user or not await self.recovery_enabled(guild.id) or
                await self.is_trusted(guild, entry.user.id) or
                not await self.module_enabled(guild.id, ACTION_MODULES.get(entry.action, ''))):
            return
        if not self.recent_entry(entry):
            return
        lock = self.recovery_locks.setdefault((guild.id, target.id), asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            if not await self.recovery_enabled(guild.id):
                return
            try:
                if entry.action == A.ban:
                    await guild.unban(discord.Object(id=target.id), reason='AntiNuke recovery')
                    return await self.recovery_notice(guild, 'AntiNuke recovery reversed an unauthorized ban.')
                if entry.action not in (A.channel_create, A.role_create, A.webhook_create):
                    return
                if not await self.recovery_safe(guild, target.id):
                    return await self.recovery_notice(guild, 'AntiNuke recovery skipped a resource referenced by bot settings.')
                if entry.action == A.channel_create:
                    resource = await guild.fetch_channel(target.id)
                elif entry.action == A.role_create:
                    resource = next((role for role in await guild.fetch_roles() if role.id == target.id and not role.managed), None)
                else:
                    resource = await self.bot.fetch_webhook(target.id)
                    if resource.guild_id != guild.id:
                        return
                if resource:
                    await resource.delete(reason='AntiNuke recovery')
                    await self.recovery_notice(guild, 'AntiNuke recovery removed an unauthorized resource.')
            except discord.NotFound:
                pass
            except (discord.HTTPException, asyncio.TimeoutError):
                logging.exception('AntiNuke recovery failed to undo an unauthorized action')

    async def recover_deleted(self, target, action):
        guild = target.guild
        if not await self.recovery_enabled(guild.id) or not await self.module_enabled(guild.id, ACTION_MODULES.get(action, '')):
            return
        lock = self.recovery_locks.setdefault((guild.id, target.id), asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            try:
                actor = None
                for attempt in range(3):
                    async for entry in guild.audit_logs(limit=5, action=action):
                        if (entry.target and entry.target.id == target.id and entry.user and
                                self.recent_entry(entry)):
                            actor = entry.user
                            break
                    if actor:
                        break
                    if attempt < 2:
                        await asyncio.sleep(1)
                if (not actor or await self.is_trusted(guild, actor.id) or not await self.recovery_enabled(guild.id) or
                        not await self.handle(guild, action, 'Deleted resource', entry=entry)):
                    return
                if not await self.recovery_safe(guild, target.id):
                    return await self.recovery_notice(guild, 'AntiNuke recovery skipped a deleted resource referenced by bot settings.')
                if action == A.channel_delete:
                    await target.clone(reason='AntiNuke recovery')
                    text = 'AntiNuke recovery recreated a channel with a new ID; its message history was not restored.'
                else:
                    if target.managed:
                        return
                    await guild.create_role(name=target.name, permissions=target.permissions, colour=target.colour,
                                            hoist=target.hoist, mentionable=target.mentionable, reason='AntiNuke recovery')
                    text = 'AntiNuke recovery recreated a role with a new ID; its member assignments were not restored.'
                await self.recovery_notice(guild, text)
            except (discord.HTTPException, asyncio.TimeoutError):
                logging.exception('AntiNuke recovery could not recreate a deleted resource')

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        triggered = False
        for name, action in PROTECTIONS.items():
            if action is not None and entry.action == action:
                triggered = await self.handle(entry.guild, action, name, entry=entry)
                break
        if triggered and entry.action in (A.ban, A.channel_create, A.role_create, A.webhook_create):
            await self.recover_created(entry)
        if entry.action in (A.member_prune, A.integration_create, A.integration_update, A.integration_delete):
            await self.monitor_extra_audit(entry)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self.recover_deleted(channel, A.channel_delete)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        await self.recover_deleted(role, A.role_delete)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        await self.monitor_dangerous_role(before, after)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or not message.mention_everyone:
            return
        row = await antinuke_row(message.guild.id)
        if not row or not row[0] or await self.is_trusted(message.guild, message.author.id):
            return
        if not await self.module_enabled(message.guild.id, 'everyoneMention'):
            return
        if row[1] != "warn":
            try:
                await message.delete()
            except discord.HTTPException:
                pass
        await self.punish(message.guild, message.author.id, f"{self.bot.user.name} Antinuke | Everyone ping", row[1])


async def setup(bot):
    await bot.add_cog(Security(bot))
