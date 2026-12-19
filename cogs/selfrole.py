import json
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, error, qembed, spaced
from utils.banners import banner
from utils.components import finish, button, row, panel, Owned, TextModal


async def get(gid):
    r = await db.fetchone("SELECT channel_id, message_id, title, color, roles FROM selfrole WHERE guild_id=?", gid)
    return {"channel": r[0], "message": r[1], "title": r[2], "color": r[3], "roles": json.loads(r[4])} if r else None


def panel_view(guild, s):
    sel = ui.Select(custom_id="selfrole:pick", placeholder="Select your roles...", min_values=0, max_values=max(1, len(s["roles"])),
                    options=[discord.SelectOption(label=getattr(guild.get_role(r), "name", str(r))[:100], value=str(r)) for r in s["roles"][:25]])
    r = ui.ActionRow()
    r.add_item(sel)
    v = ui.LayoutView(timeout=None)
    v.add_item(ui.Container(ui.TextDisplay(f"## {s['title']}\n> Choose your roles from the select menu below."), sep(), r,
                            accent_colour=int(s["color"].lstrip("#"), 16)))
    return v


class SelfRole(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.execute("CREATE TABLE IF NOT EXISTS selfrole (guild_id INTEGER PRIMARY KEY, channel_id INTEGER, message_id INTEGER, title TEXT, color TEXT, roles TEXT)")

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    @commands.group(name="selfrole", invoke_without_command=True, extras={"perm": "Manage Roles"}, case_insensitive=True)
    async def selfrole(self, ctx):
        """Self-role panel so members can pick their own roles."""
        await ctx.invoke(self.bot.get_command("help"), command="selfrole")

    @selfrole.command(name="setup", extras={"perm": "Manage Roles"})
    @commands.has_permissions(manage_roles=True)
    async def sr_setup(self, ctx):
        """Configure and send a self-role panel."""
        s = Owned(ctx)
        st = {"roles": [], "title": "Choose Your Roles", "color": "#26272F", "channel": None}

        def page():
            roles = ui.RoleSelect(placeholder="Search and select roles for the panel...", max_values=25,
                                  default_values=[discord.Object(id=r) for r in st["roles"]])
            ch = ui.ChannelSelect(placeholder="Search and select channel to send the panel to...", channel_types=[discord.ChannelType.text],
                                  default_values=[discord.Object(id=st["channel"])] if st["channel"] else [])

            async def r_cb(i):
                st["roles"] = [r.id for r in roles.values if not r.managed and r < i.guild.me.top_role]
                await i.response.edit_message(view=page())

            async def c_cb(i):
                st["channel"] = ch.values[0].id
                await i.response.edit_message(view=page())
            roles.callback, ch.callback = s.guard(r_cb), s.guard(c_cb)

            async def appearance(i):
                async def done(mi, vals):
                    st["title"] = vals[0] or st["title"]
                    c = (vals[1] or st["color"]).strip()
                    st["color"] = c if c.startswith("#") else "#" + c
                    await mi.response.edit_message(view=page())
                await i.response.send_modal(TextModal("Appearance", [("Title", st["title"], False, True), ("Color (hex)", st["color"], False, True)], done))

            async def send(i):
                if not st["roles"] or not st["channel"]:
                    return await i.response.send_message("Select roles and a channel first.", ephemeral=True)
                channel = i.guild.get_channel(st["channel"])
                try:
                    msg = await channel.send(view=panel_view(i.guild, st))
                except (discord.HTTPException, ValueError) as e:
                    return await i.response.send_message(f"Couldn't send the panel: {e}", ephemeral=True)
                await db.execute("INSERT OR REPLACE INTO selfrole VALUES (?, ?, ?, ?, ?, ?)", i.guild_id, channel.id, msg.id, st["title"], st["color"], json.dumps(st["roles"]))
                await finish(i, "Configuration successful, selfrole panel has been sent.")

            async def cancel(i):
                await finish(i, "Config closed.")

            rl = " ".join(f"<@&{r}>" for r in st["roles"]) or "None selected"
            return panel(banner('selfrole'), ui.TextDisplay("> Configure a self-role panel that members can interact with."), sep(),
                         ui.TextDisplay(f"**Roles ({len(st['roles'])}/25):** {rl}\n**Title:** {st['title']}\n**Color:** `{st['color']}`\n"
                                        f"**Channel:** {('<#' + str(st['channel']) + '>') if st['channel'] else '*Not selected*'}"),
                         row(roles), row(ch),
                         row(button("Appearance", s.guard(appearance)), button("Send Panel", s.guard(send), discord.ButtonStyle.success, disabled=not (st["roles"] and st["channel"])),
                             button("Cancel", s.guard(cancel))))
        await ctx.send(view=page())

    @selfrole.command(name="config", extras={"perm": "Manage Roles"})
    @commands.has_permissions(manage_roles=True)
    async def sr_config(self, ctx):
        """Add or remove roles on the existing panel."""
        cur = await get(ctx.guild.id)
        if not cur:
            return await ctx.send(view=error("No selfrole panel found. Run `selfrole setup` first."))
        s = Owned(ctx)
        pending = {"add": [], "remove": None}

        def page():
            add = ui.RoleSelect(placeholder="Add Roles", max_values=25)
            parts = []

            async def a_cb(i):
                pending["add"] = [r.id for r in add.values if not r.managed and r < i.guild.me.top_role]
                await i.response.defer()
            add.callback = s.guard(a_cb)
            parts.append(row(add))
            if cur["roles"]:
                rem = ui.Select(placeholder="Select a role to remove...", options=[
                    discord.SelectOption(label=getattr(ctx.guild.get_role(r), "name", str(r))[:100], value=str(r)) for r in cur["roles"][:25]])

                async def r_cb(i):
                    pending["remove"] = int(rem.values[0])
                    await i.response.defer()
                rem.callback = s.guard(r_cb)
                parts.append(row(rem))

            async def apply(i, mode):
                if mode == "add":
                    cur["roles"] = (cur["roles"] + [r for r in pending["add"] if r not in cur["roles"]])[:25]
                elif pending["remove"] in cur["roles"]:
                    cur["roles"].remove(pending["remove"])
                await db.execute("UPDATE selfrole SET roles=? WHERE guild_id=?", json.dumps(cur["roles"]), i.guild_id)
                ch = i.guild.get_channel(cur["channel"])
                try:
                    msg = await ch.fetch_message(cur["message"])
                    if cur["roles"]:
                        await msg.edit(view=panel_view(i.guild, cur))
                except (discord.HTTPException, AttributeError):
                    pass
                await i.response.edit_message(view=page())

            async def add_sel(i):
                await apply(i, "add")

            async def rem_sel(i):
                await apply(i, "remove")

            async def close(i):
                await finish(i, "Config closed.")
            rl = " ".join(f"<@&{r}>" for r in cur["roles"]) or "None"
            return panel(ui.TextDisplay(f"## Reaction Role Config\nChannel: <#{cur['channel']}> - Roles: {len(cur['roles'])}/25\n"
                                        f"Title: {cur['title']} - Color: {cur['color']}\n**Current Roles:** {rl}"),
                         sep(), *parts,
                         row(button("Add Selected", s.guard(add_sel), discord.ButtonStyle.success), button("Remove Selected", s.guard(rem_sel), discord.ButtonStyle.danger),
                             button("Close", s.guard(close))))
        await ctx.send(view=page())

    @selfrole.command(name="reset", extras={"perm": "Manage Roles"})
    @commands.has_permissions(manage_roles=True)
    async def sr_reset(self, ctx):
        """Delete the selfrole panel config."""
        await db.execute("DELETE FROM selfrole WHERE guild_id=?", ctx.guild.id)
        await ctx.send(embed=qembed("Selfrole configuration has been reset.", ctx.guild))

    @commands.Cog.listener()
    async def on_interaction(self, i: discord.Interaction):
        if i.type != discord.InteractionType.component or (i.data or {}).get("custom_id") != "selfrole:pick":
            return
        cur = await get(i.guild_id)
        if not cur:
            return await i.response.send_message("This panel is no longer active.", ephemeral=True)
        chosen = {int(v) for v in i.data.get("values", [])}
        panel_roles = [i.guild.get_role(r) for r in cur["roles"]]
        add = [r for r in panel_roles if r and r.id in chosen and r not in i.user.roles]
        rem = [r for r in panel_roles if r and r.id not in chosen and r in i.user.roles]
        try:
            if add:
                await i.user.add_roles(*add, reason="Selfrole")
            if rem:
                await i.user.remove_roles(*rem, reason="Selfrole")
        except discord.HTTPException:
            return await i.response.send_message("I couldn't update your roles.", ephemeral=True)
        txt = []
        if add:
            txt.append("**Added:** " + ", ".join(r.mention for r in add))
        if rem:
            txt.append("**Removed:** " + ", ".join(r.mention for r in rem))
        await i.response.send_message("\n".join(txt) or "No changes.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(SelfRole(bot))
