import datetime
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.checks import premium, owner_or_extraowner, server_owner, is_extraowner
from utils.ui import success, error, sep, box

A = discord.AuditLogAction
# event -> audit log action jo check hoga
PROTECTIONS = {
    "Anti Ban": A.ban, "Anti Kick": A.kick, "Anti Unban": A.unban, "Anti Bot Add": A.bot_add,
    "Anti Channel Create": A.channel_create, "Anti Channel Delete": A.channel_delete,
    "Anti Channel Update": A.channel_update, "Anti Role Create": A.role_create,
    "Anti Role Delete": A.role_delete, "Anti Role Update": A.role_update,
    "Anti Webhook Create": A.webhook_create, "Anti Guild Update": A.guild_update,
    "Anti Emoji Delete": A.emoji_delete, "Anti Everyone Ping": None,
}
NOT_CONFIGURED = "Antinuke is not configured. Run `antinuke enable` first."


async def antinuke_row(guild_id):
    return await db.fetchone("SELECT enabled, punishment FROM antinuke WHERE guild_id=?", guild_id)


async def is_whitelisted(guild_id, user_id):
    return bool(await db.fetchone("SELECT 1 FROM whitelist WHERE guild_id=? AND user_id=?", guild_id, user_id))


class PunishmentSelect(ui.Select):
    def __init__(self, author_id):
        self.author_id = author_id
        super().__init__(placeholder="Choose punishment...", options=[
            discord.SelectOption(label="Ban", value="ban", description="Ban the nuker"),
            discord.SelectOption(label="Kick", value="kick", description="Kick the nuker"),
            discord.SelectOption(label="Strip Roles", value="strip", description="Remove all roles from the nuker"),
        ])

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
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

    # ---------------- antinuke ----------------
    @commands.group(name="antinuke", invoke_without_command=True, extras={"perm": "Server Owner / Extra Owner"}, case_insensitive=True)
    @commands.guild_only()
    async def antinuke(self, ctx):
        """Protect your server from nukers, malicious bots and mass pings."""
        await ctx.invoke(self.bot.get_command("help"), command="antinuke")

    @antinuke.command(name="enable", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    @premium("ANTINUKE_PREMIUM")
    async def an_enable(self, ctx):
        """Enable antinuke protection for this server."""
        await db.execute("INSERT INTO antinuke (guild_id, enabled) VALUES (?, 1) "
                         "ON CONFLICT(guild_id) DO UPDATE SET enabled=1", ctx.guild.id)
        lines = "\n".join(f"{E.TICK} {p}" for p in PROTECTIONS)
        await ctx.send(view=box(ui.TextDisplay(f"### {E.CATEGORY['Security']} Antinuke Enabled\n"
                                               f"Your server is now protected.\n\n{lines}")))

    @antinuke.command(name="disable", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    @premium("ANTINUKE_PREMIUM")
    async def an_disable(self, ctx):
        """Disable antinuke protection."""
        if not await antinuke_row(ctx.guild.id):
            return await ctx.send(view=error(NOT_CONFIGURED))
        await db.execute("UPDATE antinuke SET enabled=0 WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success("Antinuke has been **disabled**."))

    @antinuke.command(name="config", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    @premium("ANTINUKE_PREMIUM")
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

    @antinuke.command(name="status", extras={"perm": "Server Owner / Extra Owner"})
    @owner_or_extraowner()
    @premium("ANTINUKE_PREMIUM")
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
    @premium("ANTINUKE_PREMIUM")
    async def an_reset(self, ctx):
        """Reset all antinuke settings."""
        for t in ("antinuke", "whitelist"):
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

    async def handle(self, guild: discord.Guild, action: discord.AuditLogAction, name: str):
        row = await antinuke_row(guild.id)
        if not row or not row[0]:
            return
        try:
            async for entry in guild.audit_logs(limit=1, action=action):
                if (discord.utils.utcnow() - entry.created_at) > datetime.timedelta(seconds=15):
                    return
                if not entry.user or await self.is_trusted(guild, entry.user.id):
                    return
                await self.punish(guild, entry.user.id, f"{self.bot.user.name} Antinuke | {name}", row[1])
                if action == A.bot_add and entry.target:  # rogue bot ko bhi nikaalo
                    await self.punish(guild, entry.target.id, f"{self.bot.user.name} Antinuke | Unauthorized bot", "ban")
        except discord.Forbidden:
            pass

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        for name, action in PROTECTIONS.items():
            if action is not None and entry.action == action:
                await self.handle(entry.guild, action, name)
                break

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot or not message.mention_everyone:
            return
        row = await antinuke_row(message.guild.id)
        if not row or not row[0] or await self.is_trusted(message.guild, message.author.id):
            return
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        await self.punish(message.guild, message.author.id, f"{self.bot.user.name} Antinuke | Everyone ping", row[1])


async def setup(bot):
    await bot.add_cog(Security(bot))
