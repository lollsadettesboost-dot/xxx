import datetime
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, qembed, status_view
from utils.banners import banner
from utils.components import finish, button, row, panel, header, Owned, confirm_view

TYPES = {
    "message": ("Message Logs", "message-logs"),
    "member": ("Member Logs", "member-logs"),
    "mod": ("Moderation Logs", "mod-logs"),
    "server": ("Server Logs", "server-logs"),
    "voice": ("Voice Logs", "voice-logs"),
}
GREEN, RED, YELLOW, BLUE = 0x57F287, 0xED4245, 0xFEE75C, 0x5865F2
NOT_CONFIGURED = "### Not Configured\nRun `logging setup` to configure logging."


async def get_cfg(gid):
    r = await db.fetchone("SELECT enabled, message, member, mod, server, voice FROM logging WHERE guild_id=?", gid)
    if not r:
        return None
    return {"enabled": bool(r[0]), **dict(zip(TYPES, r[1:]))}


class LoggingSetup(Owned):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        self.channels = {}

    def start(self):
        async def auto(i):
            await i.response.edit_message(view=panel(ui.TextDisplay(f"> {E.LOADING} configuring logging channels...")), attachments=[])
            g = i.guild
            ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
                  g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)}
            try:
                cat = await g.create_category(f"{self.ctx.bot.user.name} Logs", overwrites=ow, reason="Logging setup")
                for key, (_, name) in TYPES.items():
                    ch = await g.create_text_channel(name, category=cat, reason="Logging setup")
                    self.channels[key] = ch.id
            except discord.Forbidden:
                return await i.edit_original_response(view=panel(ui.TextDisplay(f"{E.CROSS} · I need **Manage Channels** permission.")))
            await self.save(g.id)
            try:
                await i.delete_original_response()
            except discord.HTTPException:
                pass
            await i.channel.send(embed=qembed("Channels created successfully, logging system is enabled."))

        async def manual(i):
            await i.response.edit_message(view=self.manual_page())

        return panel(
            banner("logging"),
            ui.TextDisplay("> You can either autoconfigure the logging channels or select yourself."),
            sep(),
            row(button("Auto Configure", self.guard(auto), discord.ButtonStyle.primary),
                button("Self Config", self.guard(manual), discord.ButtonStyle.secondary)),
        )

    def manual_page(self):
        info = {"message": ("Message Logs", "message edits, deletes, bulk deletes"), "member": ("Member Logs", "joins, leaves, kicks, role & nick changes"),
                "mod": ("Moderation Logs", "bans, unbans, timeouts"), "voice": ("Voice Logs", "VC joins, leaves, moves, state changes"),
                "server": ("Server Logs", "channels, roles, emoji, stickers, server settings")}
        parts = [ui.TextDisplay("## Logging Setup\n> You have selected self configuration, you can select the logging channels through the menus below."), sep()]
        for key, (label, desc) in info.items():
            ch = ui.ChannelSelect(placeholder="Select a channel", channel_types=[discord.ChannelType.text],
                                  default_values=[discord.Object(id=self.channels[key])] if key in self.channels else [])

            def make(k, s_):
                async def cb(i):
                    self.channels[k] = s_.values[0].id
                    await i.response.edit_message(view=self.manual_page())
                return self.guard(cb)
            ch.callback = make(key, ch)
            parts += [ui.TextDisplay(f"**{label}**\n{desc}"), row(ch)]

        async def save(i):
            if not self.channels:
                return await i.response.send_message("Select at least one log channel first.", ephemeral=True)
            await self.save(i.guild_id)
            await finish(i, "Channels saved, logging system is enabled.")

        async def cancel(i):
            await finish(i, "Setup cancelled.")
        parts.append(row(button("Confirm Setup", self.guard(save), discord.ButtonStyle.success), button("Cancel", self.guard(cancel))))
        return panel(*parts)

    async def save(self, gid):
        await db.execute("INSERT OR REPLACE INTO logging (guild_id, enabled, message, member, mod, server, voice) VALUES (?, 1, ?, ?, ?, ?, ?)",
                         gid, *(self.channels.get(k) for k in TYPES))
        self.cog.cache.pop(gid, None)


class Logging(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cache = {}

    async def cog_load(self):
        await db.execute("CREATE TABLE IF NOT EXISTS logging (guild_id INTEGER PRIMARY KEY, enabled INTEGER, "
                         "message INTEGER, member INTEGER, mod INTEGER, server INTEGER, voice INTEGER)")

    async def cfg(self, gid):
        if gid not in self.cache:
            self.cache[gid] = await get_cfg(gid)
        return self.cache[gid]

    # ---------------- commands
    @commands.group(name="logging", aliases=["logs"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def logging(self, ctx):
        """Log server events to dedicated channels."""
        await ctx.invoke(self.bot.get_command("help"), command="logging")

    @logging.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def log_setup(self, ctx):
        """Auto-create log channels or pick your own."""
        await ctx.send(view=LoggingSetup(ctx, self).start())

    async def _toggle(self, ctx, on: bool):
        c = await get_cfg(ctx.guild.id)
        if not c:
            return await ctx.send(view=panel(ui.TextDisplay(NOT_CONFIGURED), timeout=None))
        if c["enabled"] == on:
            return await ctx.send(view=panel(ui.TextDisplay(f"### Already {'Enabled' if on else 'Disabled'}\n"
                                                            f"Logging is already {'active' if on else 'disabled'} for this server."), timeout=None))
        await db.execute("UPDATE logging SET enabled=? WHERE guild_id=?", int(on), ctx.guild.id)
        self.cache.pop(ctx.guild.id, None)
        if on:
            await ctx.send(view=status_view("👥 Logging Enabled", "Events will now be logged to the configured channels.\nRun `logging disable` to pause logging."))
        else:
            await ctx.send(view=panel(header(ctx.guild, "> Logging has been disabled."), ui.TextDisplay("You can use `logging setup` to set it up again."), timeout=None))

    @logging.command(name="enable", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def log_enable(self, ctx):
        """Enable logging."""
        await self._toggle(ctx, True)

    @logging.command(name="disable", aliases=["off"], extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def log_disable(self, ctx):
        """Disable logging."""
        await self._toggle(ctx, False)

    @logging.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def log_reset(self, ctx):
        """Reset logging configuration."""
        if not await get_cfg(ctx.guild.id):
            return await ctx.send(view=panel(ui.TextDisplay(NOT_CONFIGURED), timeout=None))

        async def yes(i):
            await db.execute("DELETE FROM logging WHERE guild_id=?", i.guild_id)
            self.cache.pop(i.guild_id, None)
            await finish(i, "Logging configuration has been reset.", ctx.guild)
        await ctx.send(view=confirm_view(ctx, "Do you really want to proceed with the reset?", "Confirm Reset", yes))

    # ---------------- sender
    async def log(self, guild: discord.Guild, kind: str, embed: discord.Embed):
        if not guild:
            return
        c = await self.cfg(guild.id)
        if not c or not c["enabled"] or not c.get(kind):
            return
        ch = guild.get_channel(c[kind])
        if ch:
            embed.timestamp = discord.utils.utcnow()
            try:
                await ch.send(embed=embed)
            except discord.HTTPException:
                pass

    @staticmethod
    def emb(title, color, user=None, desc=None):
        e = discord.Embed(title=title, color=color, description=desc)
        if user:
            e.set_author(name=user.name, icon_url=user.display_avatar.url)
            e.set_footer(text=f"ID: {user.id}")
        return e

    async def executor(self, guild, action, target_id=None):
        try:
            async for entry in guild.audit_logs(limit=3, action=action):
                if (target_id is None or getattr(entry.target, "id", None) == target_id) and \
                        discord.utils.utcnow() - entry.created_at < datetime.timedelta(seconds=10):
                    return entry
        except discord.Forbidden:
            pass
        return None

    # ---------------- message logs
    @commands.Cog.listener()
    async def on_message_delete(self, m: discord.Message):
        if not m.guild or m.author.bot:
            return
        e = self.emb("Message Deleted", RED, m.author, f"**Channel:** {m.channel.mention}\n\n{m.content[:3500] or '*No text*'}")
        if m.attachments:
            e.add_field(name="Attachments", value="\n".join(a.filename for a in m.attachments)[:1024])
        await self.log(m.guild, "message", e)

    @commands.Cog.listener()
    async def on_message_edit(self, b: discord.Message, a: discord.Message):
        if not b.guild or b.author.bot or b.content == a.content:
            return
        e = self.emb("Message Edited", YELLOW, b.author, f"**Channel:** {b.channel.mention} • [Jump]({a.jump_url})")
        e.add_field(name="Before", value=b.content[:1024] or "*No text*", inline=False)
        e.add_field(name="After", value=a.content[:1024] or "*No text*", inline=False)
        await self.log(b.guild, "message", e)

    @commands.Cog.listener()
    async def on_bulk_message_delete(self, msgs):
        if msgs and msgs[0].guild:
            await self.log(msgs[0].guild, "message", self.emb("Bulk Delete", RED, None,
                                                              f"**{len(msgs)}** messages deleted in {msgs[0].channel.mention}"))

    # ---------------- member logs
    @commands.Cog.listener()
    async def on_member_join(self, m: discord.Member):
        e = self.emb("Member Joined", GREEN, m, f"{m.mention} joined the server.\n**Account created:** {discord.utils.format_dt(m.created_at, 'R')}")
        e.add_field(name="Member Count", value=str(m.guild.member_count))
        await self.log(m.guild, "member", e)

    @commands.Cog.listener()
    async def on_member_remove(self, m: discord.Member):
        roles = ", ".join(r.mention for r in m.roles[1:]) or "None"
        await self.log(m.guild, "member", self.emb("Member Left", RED, m, f"{m.mention} left the server.\n**Roles:** {roles[:1000]}"))
        entry = await self.executor(m.guild, discord.AuditLogAction.kick, m.id)
        if entry:
            await self.log(m.guild, "mod", self.emb("Member Kicked", RED, m, f"**Moderator:** {entry.user.mention}\n**Reason:** {entry.reason or 'None'}"))

    @commands.Cog.listener()
    async def on_member_update(self, b: discord.Member, a: discord.Member):
        if b.nick != a.nick:
            await self.log(a.guild, "member", self.emb("Nickname Changed", YELLOW, a, f"**Before:** {b.nick or 'None'}\n**After:** {a.nick or 'None'}"))
        added = [r.mention for r in a.roles if r not in b.roles]
        removed = [r.mention for r in b.roles if r not in a.roles]
        if added or removed:
            desc = (f"**Added:** {', '.join(added)}\n" if added else "") + (f"**Removed:** {', '.join(removed)}" if removed else "")
            await self.log(a.guild, "member", self.emb("Roles Updated", BLUE, a, desc))
        if b.timed_out_until != a.timed_out_until:
            if a.is_timed_out():
                await self.log(a.guild, "mod", self.emb("Member Muted", YELLOW, a, f"**Until:** {discord.utils.format_dt(a.timed_out_until, 'F')}"))
            else:
                await self.log(a.guild, "mod", self.emb("Member Unmuted", GREEN, a))

    # ---------------- moderation logs
    @commands.Cog.listener()
    async def on_member_ban(self, g, user):
        entry = await self.executor(g, discord.AuditLogAction.ban, user.id)
        desc = f"**Moderator:** {entry.user.mention}\n**Reason:** {entry.reason or 'None'}" if entry else None
        await self.log(g, "mod", self.emb("Member Banned", RED, user, desc))

    @commands.Cog.listener()
    async def on_member_unban(self, g, user):
        entry = await self.executor(g, discord.AuditLogAction.unban, user.id)
        await self.log(g, "mod", self.emb("Member Unbanned", GREEN, user, f"**Moderator:** {entry.user.mention}" if entry else None))

    # ---------------- server logs
    @commands.Cog.listener()
    async def on_guild_channel_create(self, ch):
        await self.log(ch.guild, "server", self.emb("Channel Created", GREEN, None, f"{ch.mention} (`{ch.name}`)"))

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, ch):
        await self.log(ch.guild, "server", self.emb("Channel Deleted", RED, None, f"`#{ch.name}`"))

    @commands.Cog.listener()
    async def on_guild_channel_update(self, b, a):
        if b.name != a.name:
            await self.log(a.guild, "server", self.emb("Channel Renamed", YELLOW, None, f"{a.mention}\n**Before:** {b.name}\n**After:** {a.name}"))

    @commands.Cog.listener()
    async def on_guild_role_create(self, r):
        await self.log(r.guild, "server", self.emb("Role Created", GREEN, None, f"{r.mention} (`{r.name}`)"))

    @commands.Cog.listener()
    async def on_guild_role_delete(self, r):
        await self.log(r.guild, "server", self.emb("Role Deleted", RED, None, f"`@{r.name}`"))

    @commands.Cog.listener()
    async def on_guild_role_update(self, b, a):
        changes = []
        if b.name != a.name:
            changes.append(f"**Name:** {b.name} → {a.name}")
        if b.colour != a.colour:
            changes.append(f"**Color:** {b.colour} → {a.colour}")
        if b.permissions != a.permissions:
            changes.append("**Permissions changed**")
        if changes:
            await self.log(a.guild, "server", self.emb("Role Updated", YELLOW, None, f"{a.mention}\n" + "\n".join(changes)))

    @commands.Cog.listener()
    async def on_guild_update(self, b, a):
        if b.name != a.name:
            await self.log(a, "server", self.emb("Server Renamed", YELLOW, None, f"**Before:** {b.name}\n**After:** {a.name}"))

    # ---------------- voice logs
    @commands.Cog.listener()
    async def on_voice_state_update(self, m, b, a):
        if b.channel == a.channel:
            return
        if not b.channel:
            e = self.emb("Joined Voice", GREEN, m, f"{m.mention} joined {a.channel.mention}")
        elif not a.channel:
            e = self.emb("Left Voice", RED, m, f"{m.mention} left {b.channel.mention}")
        else:
            e = self.emb("Moved Voice", YELLOW, m, f"{m.mention} moved {b.channel.mention} → {a.channel.mention}")
        await self.log(m.guild, "voice", e)


async def setup(bot):
    await bot.add_cog(Logging(bot))
