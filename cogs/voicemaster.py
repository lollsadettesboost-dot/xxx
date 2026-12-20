import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, error, ACCENT, not_configured_view, qembed
from utils.checks import premium
from utils.components import finish, button, row, panel, header, Owned, TextModal, confirm_view

NOT_SET = "### Not Configured\nVoice manager isn't set up in this server.\n-# Run `voicemaster setup` first."


def interface():
    v = ui.LayoutView(timeout=None)
    r1, r2 = ui.ActionRow(), ui.ActionRow()
    for label, emoji, cid in (("Lock", "🔒", "vm:lock"), ("Unlock", "🔓", "vm:unlock"), ("Hide", "🙈", "vm:hide"), ("Unhide", "👁️", "vm:unhide")):
        r1.add_item(ui.Button(label=label, emoji=emoji, custom_id=cid))
    for label, emoji, cid in (("Limit", "👥", "vm:limit"), ("Rename", "✏️", "vm:rename"), ("Claim", "👑", "vm:claim"), ("Kick", "👢", "vm:kick")):
        r2.add_item(ui.Button(label=label, emoji=emoji, custom_id=cid))
    v.add_item(ui.Container(ui.TextDisplay("## Voice Manager\n> Join the **Join to Create** channel to get your own voice channel, "
                                           "then control it with the buttons below."), sep(), r1, r2, accent_colour=ACCENT))
    return v


class VoiceMaster(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS vm_config (guild_id INTEGER PRIMARY KEY, category_id INTEGER, creator_id INTEGER, interface_id INTEGER,
            name_format TEXT DEFAULT '{user}''s channel', default_limit INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS vm_channels (channel_id INTEGER PRIMARY KEY, guild_id INTEGER, owner_id INTEGER);
        """)
        await db.conn.commit()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def cfg(self, gid):
        return await db.fetchone("SELECT category_id, creator_id, interface_id, name_format, default_limit FROM vm_config WHERE guild_id=?", gid)

    @commands.group(name="voicemaster", aliases=["vm"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def voicemaster(self, ctx):
        """Join2Create private voice channels."""
        await ctx.invoke(self.bot.get_command("help"), command="voicemaster")

    @voicemaster.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    @commands.bot_has_permissions(manage_channels=True, move_members=True)
    @premium("VOICEMASTER_PREMIUM")
    async def vm_setup(self, ctx):
        """Create the Join to Create system."""
        if await self.cfg(ctx.guild.id):
            return await ctx.send(view=error("VoiceMaster is already set up. Use `voicemaster reset` first."))
        cat = await ctx.guild.create_category("VoiceMaster")
        creator = await ctx.guild.create_voice_channel("➕ Join to Create", category=cat)
        iface = await ctx.guild.create_text_channel("interface", category=cat,
                                                    overwrites={ctx.guild.default_role: discord.PermissionOverwrite(send_messages=False)})
        await iface.send(view=interface())
        await db.execute("INSERT INTO vm_config (guild_id, category_id, creator_id, interface_id) VALUES (?, ?, ?, ?)", ctx.guild.id, cat.id, creator.id, iface.id)
        await ctx.send(embed=qembed(f"VoiceMaster setup completed successfully.\nJoin {creator.mention} to create your own channel."))

    @voicemaster.command(name="config", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    @premium("VOICEMASTER_PREMIUM")
    async def vm_config(self, ctx):
        """Change the default channel name and user limit."""
        c = await self.cfg(ctx.guild.id)
        if not c:
            return await ctx.send(view=error("VoiceMaster is not set up in this server.\nRun `voicemaster setup` first."))
        s = Owned(ctx)

        async def edit(i):
            async def done(mi, vals):
                lim = int(vals[1]) if vals[1].isdigit() and int(vals[1]) <= 99 else 0
                await db.execute("UPDATE vm_config SET name_format=?, default_limit=? WHERE guild_id=?", vals[0] or "{user}'s channel", lim, mi.guild_id)
                await mi.response.edit_message(view=panel(ui.TextDisplay(f"{E.TICK} | Voice Manager settings updated.")))
            await i.response.send_modal(TextModal("Voice Manager", [("Channel name ({user} = owner)", c[3], False, True), ("Default user limit (0 = none)", str(c[4]), False, True)], done))
        await ctx.send(view=panel(ui.TextDisplay(f"## Voice Manager\n**Creator:** <#{c[1]}>\n**Interface:** <#{c[2]}>\n**Name format:** `{c[3]}`\n**Default limit:** {c[4] or 'None'}"),
                                  sep(), row(button("Edit Settings", s.guard(edit), discord.ButtonStyle.primary))))

    @voicemaster.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    @premium("VOICEMASTER_PREMIUM")
    async def vm_reset(self, ctx):
        """Remove the VoiceMaster system and its channels."""
        c = await self.cfg(ctx.guild.id)
        if not c:
            return await ctx.send(view=not_configured_view("Voice Manager", "Voice manager isn't set up in this server.", "voicemaster"))

        async def yes(i):
            for cid in (c[1], c[2], c[0]):
                ch = i.guild.get_channel(cid)
                if ch:
                    try:
                        await ch.delete(reason="VoiceMaster reset")
                    except discord.HTTPException:
                        pass
            await db.execute("DELETE FROM vm_config WHERE guild_id=?", i.guild_id)
            await finish(i, "VoiceMaster configuration has been reset.", ctx.guild)
        await ctx.send(view=confirm_view(ctx, "Do you really want to proceed with the reset?", "Confirm Reset", yes))

    # ---------------- join to create
    @commands.Cog.listener()
    async def on_voice_state_update(self, m: discord.Member, b, a):
        c = await self.cfg(m.guild.id)
        if not c:
            return
        if a.channel and a.channel.id == c[1]:
            cat = m.guild.get_channel(c[0])
            ch = await m.guild.create_voice_channel(c[3].replace("{user}", m.display_name)[:100], category=cat, user_limit=c[4],
                                                    overwrites={m: discord.PermissionOverwrite(connect=True, manage_channels=True, move_members=True)})
            await db.execute("INSERT INTO vm_channels VALUES (?, ?, ?)", ch.id, m.guild.id, m.id)
            try:
                await m.move_to(ch)
            except discord.HTTPException:
                await ch.delete()
        if b.channel and b.channel.id != c[1] and not b.channel.members:
            if await db.fetchone("SELECT 1 FROM vm_channels WHERE channel_id=?", b.channel.id):
                await db.execute("DELETE FROM vm_channels WHERE channel_id=?", b.channel.id)
                try:
                    await b.channel.delete(reason="VoiceMaster channel empty")
                except discord.HTTPException:
                    pass

    @commands.Cog.listener()
    async def on_interaction(self, i: discord.Interaction):
        if i.type != discord.InteractionType.component:
            return
        cid = (i.data or {}).get("custom_id", "")
        if not cid.startswith("vm:"):
            return
        vc = i.user.voice.channel if i.user.voice else None
        row_ = vc and await db.fetchone("SELECT owner_id FROM vm_channels WHERE channel_id=?", vc.id)
        if not row_:
            return await i.response.send_message("You need to be in your own VoiceMaster channel.", ephemeral=True)
        act = cid[3:]
        if act == "claim":
            if row_[0] != i.user.id and i.guild.get_member(row_[0]) in vc.members:
                return await i.response.send_message("The owner is still in the channel.", ephemeral=True)
            await db.execute("UPDATE vm_channels SET owner_id=? WHERE channel_id=?", i.user.id, vc.id)
            return await i.response.send_message("👑 You now own this channel.", ephemeral=True)
        if row_[0] != i.user.id:
            return await i.response.send_message("Only the channel owner can do that.", ephemeral=True)
        everyone = i.guild.default_role
        if act in ("lock", "unlock", "hide", "unhide"):
            ow = vc.overwrites_for(everyone)
            if act in ("lock", "unlock"):
                ow.connect = False if act == "lock" else None
            else:
                ow.view_channel = False if act == "hide" else None
            await vc.set_permissions(everyone, overwrite=ow)
            return await i.response.send_message(f"Your channel has been **{act}ed**." if act.endswith("k") else f"Your channel is now **{'hidden' if act == 'hide' else 'visible'}**.", ephemeral=True)
        if act in ("limit", "rename"):
            async def done(mi, vals):
                if act == "limit":
                    n = int(vals[0]) if vals[0].isdigit() and int(vals[0]) <= 99 else 0
                    await vc.edit(user_limit=n)
                    await mi.response.send_message(f"User limit set to **{n or 'none'}**.", ephemeral=True)
                else:
                    await vc.edit(name=vals[0][:100])
                    await mi.response.send_message(f"Channel renamed to **{vals[0][:100]}**.", ephemeral=True)
            return await i.response.send_modal(TextModal("Set Limit" if act == "limit" else "Rename Channel",
                                                         [("User limit (0-99)" if act == "limit" else "New name", None, False, True)], done))
        if act == "kick":
            others = [m for m in vc.members if m.id != i.user.id]
            if not others:
                return await i.response.send_message("Nobody else is in your channel.", ephemeral=True)
            sel = ui.UserSelect(placeholder="Select a member to disconnect...")

            async def k(si):
                t = sel.values[0]
                if isinstance(t, discord.Member) and t in vc.members:
                    await t.move_to(None)
                    await vc.set_permissions(t, connect=False)
                await si.response.edit_message(content=f"Disconnected **{t.display_name}**.", view=None)
            sel.callback = k
            v = ui.View(timeout=60)
            v.add_item(sel)
            await i.response.send_message(view=v, ephemeral=True)


async def setup(bot):
    await bot.add_cog(VoiceMaster(bot))
