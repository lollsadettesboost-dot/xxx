import asyncio
import weakref

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, error, ACCENT, not_configured_view, qembed
from utils.components import finish, button, row, panel, Owned, TextModal, confirm_view

NOT_SET = "### Not Configured\nVoice manager isn't set up in this server.\n-# Run `voicemaster setup` first."


CONTROLS = (
    ("lock", "Lock", " the voice channel"), ("unlock", "Unlock", " the voice channel"),
    ("hide", "Ghost", " the voice channel"), ("unhide", "Reveal", " the voice channel"),
    ("rename", "Rename", ""), ("claim", "Claim", " the voice channel"),
    ("increase", "Increase", " the user limit"), ("decrease", "Decrease", " the user limit"),
    ("delete", "Delete", ""), ("info", "View channel information", ""),
)


def interface():
    v = ui.LayoutView(timeout=None)
    rows = (ui.ActionRow(), ui.ActionRow())
    legend = []
    for index, (action, label, suffix) in enumerate(CONTROLS):
        icon = getattr(E, f"UI_VM_{action.upper()}")
        legend.append(f"> {icon} — `{label}`{suffix}")
        rows[index // 5].add_item(ui.Button(emoji=icon, custom_id=f"vm:{action}",
                                           style=discord.ButtonStyle.secondary))
    v.add_item(ui.Container(
        ui.TextDisplay("## VoiceMaster Interface\n-# Manage your voice channel by using the buttons below."),
        sep(), ui.TextDisplay("### Button Usage\n" + "\n".join(legend)),
        sep(), *rows, accent_colour=ACCENT,
    ))
    return v


class VoiceMaster(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.control_locks = weakref.WeakValueDictionary()
        self.setup_locks = weakref.WeakValueDictionary()

    def control_lock(self, channel_id):
        return self.control_locks.setdefault(channel_id, asyncio.Lock())

    async def owned_channel(self, ctx, *, claim=False):
        channel = ctx.author.voice.channel if ctx.author.voice else None
        row_ = channel and await db.fetchone('SELECT owner_id FROM vm_channels WHERE channel_id=? AND guild_id=?', channel.id, ctx.guild.id)
        if not row_:
            await ctx.send(view=error('Join a VoiceMaster-created channel first.'))
            return None, None
        if not claim and row_[0] != ctx.author.id:
            await ctx.send(view=error('Only the channel owner can do that.'))
            return None, None
        return channel, row_[0]

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS vm_config (guild_id INTEGER PRIMARY KEY, category_id INTEGER, creator_id INTEGER, interface_id INTEGER,
            name_format TEXT DEFAULT '{user}''s channel', default_limit INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS vm_channels (channel_id INTEGER PRIMARY KEY, guild_id INTEGER, owner_id INTEGER);
        """)
        async with db.conn.execute("PRAGMA table_info(vm_config)") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        if "shortcut" not in columns:
            await db.conn.execute("ALTER TABLE vm_config ADD COLUMN shortcut INTEGER NOT NULL DEFAULT 0")
        if "owns_category" not in columns:
            await db.conn.execute("ALTER TABLE vm_config ADD COLUMN owns_category INTEGER NOT NULL DEFAULT 1")
        await db.conn.commit()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def cfg(self, gid):
        return await db.fetchone("SELECT category_id, creator_id, interface_id, name_format, default_limit, shortcut FROM vm_config WHERE guild_id=?", gid)

    @commands.command(name="jointocreate", aliases=["jtc"])
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True, manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True, move_members=True)
    async def jointocreate(self, ctx, destination: str):
        """Use an existing voice channel as the VoiceMaster creator, or turn it off."""
        existing = await self.cfg(ctx.guild.id)
        shortcut = existing and existing[5]
        if destination.lower() == "off":
            if not shortcut:
                return await ctx.send(view=error("Join to Create was not configured with this command."))
            await db.execute("DELETE FROM vm_config WHERE guild_id=? AND shortcut=1", ctx.guild.id)
            return await ctx.send(view=panel(ui.TextDisplay("Join to Create disabled.")))
        if existing and not shortcut:
            return await ctx.send(view=error("VoiceMaster is already configured. Reset it before using this command."))
        try:
            channel = await commands.VoiceChannelConverter().convert(ctx, destination)
        except commands.BadArgument:
            return await ctx.send(view=error("Choose a voice channel or use `jointocreate off`."))
        await db.execute("INSERT INTO vm_config (guild_id, category_id, creator_id, interface_id, shortcut) VALUES (?, ?, ?, NULL, 1) "
                         "ON CONFLICT(guild_id) DO UPDATE SET category_id=excluded.category_id, creator_id=excluded.creator_id WHERE shortcut=1",
                         ctx.guild.id, channel.category_id, channel.id)
        current = await self.cfg(ctx.guild.id)
        if not current or not current[5] or current[1] != channel.id:
            return await ctx.send(view=error("VoiceMaster configuration changed. Please try again."))
        await ctx.send(view=panel(ui.TextDisplay(f"Join {channel.mention} to create a voice channel.")))

    @commands.group(name="voicemaster", aliases=["vm"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def voicemaster(self, ctx):
        """Join2Create private voice channels."""
        await ctx.invoke(self.bot.get_command("help"), command="voicemaster")

    @voicemaster.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    @commands.bot_has_permissions(manage_channels=True, move_members=True)
    async def vm_setup(self, ctx):
        """Create the Join to Create system."""
        creator = await self.setup_workspace(ctx.guild)
        if creator is None:
            return await ctx.send(view=error("VoiceMaster is already set up. Use `voicemaster reset` first."))
        await ctx.send(embed=qembed(f"VoiceMaster setup completed successfully.\nJoin {creator.mention} to create your own channel."))

    async def setup_workspace(self, guild, category=None):
        lock = self.setup_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            if await self.cfg(guild.id):
                return None
            created = []
            try:
                cat = category
                if cat is None:
                    cat = await guild.create_category("VoiceMaster")
                    created.append(cat)
                creator = await guild.create_voice_channel("➕ Join to Create", category=cat)
                created.append(creator)
                overwrites = dict(cat.overwrites)
                everyone = overwrites.get(guild.default_role, discord.PermissionOverwrite())
                everyone.send_messages = False
                overwrites[guild.default_role] = everyone
                iface = await guild.create_text_channel("interface", category=cat, overwrites=overwrites)
                created.append(iface)
                await iface.send(view=interface())
                async with db.transaction() as cx:
                    cursor = await cx.execute(
                        "INSERT INTO vm_config (guild_id,category_id,creator_id,interface_id,owns_category) "
                        "VALUES (?,?,?,?,?) ON CONFLICT(guild_id) DO NOTHING",
                        (guild.id, cat.id, creator.id, iface.id, int(category is None)))
                    inserted = cursor.rowcount == 1
                if inserted:
                    return creator
            except Exception:
                await self.cleanup_workspace(created)
                raise
            await self.cleanup_workspace(created)
            return None

    @staticmethod
    async def cleanup_workspace(created):
        for channel in reversed(created):
            try:
                await channel.delete(reason="Incomplete VoiceMaster setup")
            except discord.HTTPException:
                pass

    @voicemaster.command(name="interface", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def vm_interface(self, ctx):
        """Refresh the controls in the configured VoiceMaster interface channel."""
        config = await self.cfg(ctx.guild.id)
        destination = config and config[2] and ctx.guild.get_channel(config[2])
        if not destination:
            return await ctx.send(view=error("Run `voicemaster setup` to create an interface channel first."))
        permissions = destination.permissions_for(ctx.guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.read_message_history):
            return await ctx.send(view=error("I need to read and send messages in the VoiceMaster interface channel."))
        async for message in destination.history(limit=50):
            if message.author.id != self.bot.user.id or not message.components:
                continue
            if any(getattr(component, "custom_id", "") == "vm:lock"
                   for component in self.walk_message_components(message.components)):
                await message.edit(view=interface())
                break
        else:
            await destination.send(view=interface())
        await ctx.send(view=panel(ui.TextDisplay(f"VoiceMaster controls are ready in {destination.mention}.")))

    @staticmethod
    def walk_message_components(components):
        for component in components:
            yield component
            yield from VoiceMaster.walk_message_components(getattr(component, "children", ()))

    @voicemaster.command(name="config", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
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
                await mi.response.edit_message(view=panel(ui.TextDisplay(f"{E.TICK} · Voice Manager settings updated.")))
            await i.response.send_modal(TextModal("Voice Manager", [("Channel name ({user} = owner)", c[3], False, True), ("Default user limit (0 = none)", str(c[4]), False, True)], done))
        interface_name = f"<#{c[2]}>" if c[2] else "Not configured"
        await ctx.send(view=panel(ui.TextDisplay(f"## Voice Manager\n**Creator:** <#{c[1]}>\n**Interface:** {interface_name}\n**Name format:** `{c[3]}`\n**Default limit:** {c[4] or 'None'}"),
                                  sep(), row(button("Edit Settings", s.guard(edit), discord.ButtonStyle.primary))))

    @voicemaster.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def vm_reset(self, ctx):
        """Remove the VoiceMaster system and its channels."""
        c = await self.cfg(ctx.guild.id)
        if not c:
            return await ctx.send(view=not_configured_view("Voice Manager", "Voice manager isn't set up in this server.", "voicemaster"))

        async def yes(i):
            if not i.user.guild_permissions.manage_guild:
                return await i.response.send_message("Manage Server permission is required.", ephemeral=True)
            if await self.cfg(i.guild_id) != c:
                return await i.response.send_message("VoiceMaster configuration changed; run reset again.", ephemeral=True)
            ownership = await db.fetchone("SELECT owns_category FROM vm_config WHERE guild_id=?", i.guild_id)
            targets = (c[1], c[2], c[0] if ownership and ownership[0] else None)
            for cid in (() if c[5] else targets):
                ch = i.guild.get_channel(cid)
                if ch:
                    try:
                        await ch.delete(reason="VoiceMaster reset")
                    except discord.HTTPException:
                        pass
            await db.execute("DELETE FROM vm_config WHERE guild_id=?", i.guild_id)
            await finish(i, "VoiceMaster configuration has been reset.", ctx.guild)
        await ctx.send(view=confirm_view(ctx, "Do you really want to proceed with the reset?", "Confirm Reset", yes))

    @voicemaster.command(name='claim')
    async def vm_claim_text(self, ctx):
        """Claim a VoiceMaster channel after its owner leaves."""
        channel, _ = await self.owned_channel(ctx, claim=True)
        if not channel:
            return
        async with self.control_lock(channel.id):
            channel, owner = await self.owned_channel(ctx, claim=True)
            if not channel:
                return
            if owner == ctx.author.id:
                return await ctx.send(view=error('You already own this channel.'))
            if any(member.id == owner for member in channel.members):
                return await ctx.send(view=error('The current owner is still in the channel.'))
            await db.execute('UPDATE vm_channels SET owner_id=? WHERE channel_id=? AND guild_id=?', ctx.author.id, channel.id, ctx.guild.id)
        await ctx.send(view=panel(ui.TextDisplay('You now own the VoiceMaster controls. Existing Discord channel permissions are unchanged.')))

    async def vm_visibility(self, ctx, action):
        channel, _ = await self.owned_channel(ctx)
        if not channel:
            return
        async with self.control_lock(channel.id):
            channel, _ = await self.owned_channel(ctx)
            if not channel:
                return
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            if action in ('lock', 'unlock'):
                overwrite.connect = False if action == 'lock' else None
            else:
                overwrite.view_channel = False if action == 'hide' else None
            await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite, reason=f'VoiceMaster {action}')
        await ctx.send(view=panel(ui.TextDisplay(f'Voice channel: **{action}**.')))

    @voicemaster.command(name='lock')
    async def vm_lock_text(self, ctx):
        await self.vm_visibility(ctx, 'lock')

    @voicemaster.command(name='unlock')
    async def vm_unlock_text(self, ctx):
        await self.vm_visibility(ctx, 'unlock')

    @voicemaster.command(name='hide')
    async def vm_hide_text(self, ctx):
        await self.vm_visibility(ctx, 'hide')

    @voicemaster.command(name='unhide')
    async def vm_unhide_text(self, ctx):
        await self.vm_visibility(ctx, 'unhide')

    @voicemaster.command(name='limit')
    async def vm_limit_text(self, ctx, limit: int):
        if not 0 <= limit <= 99:
            return await ctx.send(view=error('Choose a limit from 0 to 99.'))
        channel, _ = await self.owned_channel(ctx)
        if not channel:
            return
        async with self.control_lock(channel.id):
            channel, _ = await self.owned_channel(ctx)
            if not channel:
                return
            await channel.edit(user_limit=limit, reason='VoiceMaster limit')
        await ctx.send(view=panel(ui.TextDisplay(f'User limit set to **{limit or "unlimited"}**.')))

    @voicemaster.command(name='rename')
    async def vm_rename_text(self, ctx, *, name: str):
        if not 1 <= len(name.strip()) <= 100:
            return await ctx.send(view=error('Choose a name from 1 to 100 characters.'))
        channel, _ = await self.owned_channel(ctx)
        if not channel:
            return
        async with self.control_lock(channel.id):
            channel, _ = await self.owned_channel(ctx)
            if not channel:
                return
            await channel.edit(name=name.strip(), reason='VoiceMaster rename')
        await ctx.send(view=panel(ui.TextDisplay('Voice channel renamed.')))

    async def vm_member_action(self, ctx, member, action):
        channel, _ = await self.owned_channel(ctx)
        if not channel:
            return
        async with self.control_lock(channel.id):
            channel, _ = await self.owned_channel(ctx)
            if not channel:
                return
            if member.id == ctx.author.id:
                return await ctx.send(view=error('Choose another member.'))
            present = any(m.id == member.id for m in channel.members)
            if action in ('kick', 'transfer') and not present:
                return await ctx.send(view=error('That member must be in your channel.'))
            if action == 'transfer':
                if member.bot:
                    return await ctx.send(view=error('Choose a human member.'))
                await db.execute('UPDATE vm_channels SET owner_id=? WHERE channel_id=? AND guild_id=?', member.id, channel.id, ctx.guild.id)
            elif action == 'kick':
                await member.move_to(None, reason='VoiceMaster kick')
            else:
                overwrite = channel.overwrites_for(member)
                overwrite.connect = action == 'permit'
                if action == 'permit':
                    overwrite.view_channel = True
                await channel.set_permissions(member, overwrite=overwrite, reason=f'VoiceMaster {action}')
                if action == 'reject' and present:
                    await member.move_to(None, reason='VoiceMaster reject')
        suffix = ' Existing Discord channel permissions are unchanged.' if action == 'transfer' else ''
        await ctx.send(view=panel(ui.TextDisplay(f'VoiceMaster **{action}** completed.{suffix}')))

    @voicemaster.command(name='permit')
    async def vm_permit_text(self, ctx, member: discord.Member):
        await self.vm_member_action(ctx, member, 'permit')

    @voicemaster.command(name='reject')
    async def vm_reject_text(self, ctx, member: discord.Member):
        await self.vm_member_action(ctx, member, 'reject')

    @voicemaster.command(name='transfer')
    async def vm_transfer_text(self, ctx, member: discord.Member):
        await self.vm_member_action(ctx, member, 'transfer')

    @voicemaster.command(name='kick')
    async def vm_kick_text(self, ctx, member: discord.Member):
        await self.vm_member_action(ctx, member, 'kick')

    # ---------------- join to create
    @commands.Cog.listener()
    async def on_voice_state_update(self, m: discord.Member, b, a):
        c = await self.cfg(m.guild.id)
        if c and a.channel and a.channel.id == c[1] and (not b.channel or b.channel.id != c[1]):
            cat = m.guild.get_channel(c[0])
            overwrites = dict(cat.overwrites) if isinstance(cat, discord.CategoryChannel) else {}
            owner = overwrites.get(m, discord.PermissionOverwrite())
            owner.view_channel = owner.connect = owner.manage_channels = owner.move_members = True
            overwrites[m] = owner
            ch = await m.guild.create_voice_channel(c[3].replace("{user}", m.display_name)[:100], category=cat,
                                                    user_limit=c[4], overwrites=overwrites)
            try:
                await db.execute("INSERT INTO vm_channels VALUES (?, ?, ?)", ch.id, m.guild.id, m.id)
            except Exception:
                try:
                    await ch.delete(reason="VoiceMaster setup failed")
                except discord.HTTPException:
                    pass
                raise
            try:
                await m.move_to(ch)
            except discord.HTTPException:
                try:
                    await ch.delete(reason="Could not move member into VoiceMaster channel")
                except discord.HTTPException:
                    pass
                else:
                    await db.execute("DELETE FROM vm_channels WHERE channel_id=?", ch.id)
        if b.channel and (not c or b.channel.id != c[1]) and not b.channel.members:
            if await db.fetchone("SELECT 1 FROM vm_channels WHERE channel_id=?", b.channel.id):
                try:
                    await b.channel.delete(reason="VoiceMaster channel empty")
                except discord.NotFound:
                    await db.execute("DELETE FROM vm_channels WHERE channel_id=?", b.channel.id)
                except discord.HTTPException:
                    pass
                else:
                    await db.execute("DELETE FROM vm_channels WHERE channel_id=?", b.channel.id)

    @commands.Cog.listener()
    async def on_interaction(self, i: discord.Interaction):
        if i.type != discord.InteractionType.component or not i.guild:
            return
        cid = (i.data or {}).get("custom_id", "")
        if not cid.startswith("vm:"):
            return
        vc = i.user.voice.channel if i.user.voice else None
        if not vc:
            return await i.response.send_message("You need to be in your own VoiceMaster channel.", ephemeral=True)
        async with self.control_lock(vc.id):
            row_ = await db.fetchone("SELECT owner_id FROM vm_channels WHERE channel_id=? AND guild_id=?", vc.id, i.guild.id)
            if not row_:
                return await i.response.send_message("You need to be in your own VoiceMaster channel.", ephemeral=True)
            act = cid[3:]
            if act == "claim":
                if row_[0] != i.user.id and any(member.id == row_[0] for member in vc.members):
                    return await i.response.send_message("The owner is still in the channel.", ephemeral=True)
                await db.execute("UPDATE vm_channels SET owner_id=? WHERE channel_id=? AND guild_id=?", i.user.id, vc.id, i.guild.id)
                return await i.response.send_message("👑 You now own the VoiceMaster controls. Existing Discord channel permissions are unchanged.", ephemeral=True)
            if act == "info":
                name = discord.utils.escape_markdown(vc.name)
                return await i.response.send_message(view=panel(ui.TextDisplay(
                    f"### Voice channel information\n**Channel:** {name}\n**Owner:** <@{row_[0]}>"
                    f"\n**Members:** {len(vc.members)}\n**User limit:** {vc.user_limit or 'Unlimited'}")),
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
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
                return await i.response.send_message(f"Voice channel: **{act}**.", ephemeral=True)
            if act in ("increase", "decrease"):
                limit = max(0, min(99, vc.user_limit + (1 if act == "increase" else -1)))
                if limit != vc.user_limit:
                    await vc.edit(user_limit=limit)
                return await i.response.send_message(view=panel(ui.TextDisplay(
                    f"User limit: **{limit or 'Unlimited'}**.")), ephemeral=True)
            if act == "delete":
                async def delete(di):
                    async with self.control_lock(vc.id):
                        current = await db.fetchone("SELECT owner_id FROM vm_channels WHERE channel_id=? AND guild_id=?", vc.id, i.guild.id)
                        voice = getattr(di.user, "voice", None)
                        if (di.guild_id != i.guild.id or di.user.id != i.user.id or not voice or
                                voice.channel != vc or not current or current[0] != di.user.id):
                            return await di.response.send_message(view=error("Only the current channel owner can do that."), ephemeral=True)
                        await di.response.defer()
                        try:
                            await vc.delete(reason="Deleted by its VoiceMaster owner")
                        except discord.HTTPException:
                            return await di.edit_original_response(view=error("I couldn't delete the voice channel."))
                        await db.execute("DELETE FROM vm_channels WHERE channel_id=? AND guild_id=?", vc.id, i.guild.id)
                    await di.edit_original_response(view=panel(ui.TextDisplay("Voice channel deleted.")))
                return await i.response.send_message(view=panel(
                    ui.TextDisplay("### Delete this voice channel?"),
                    row(button("Confirm Delete", delete, discord.ButtonStyle.danger))), ephemeral=True)
            if act in ("limit", "rename"):
                async def done(mi, vals):
                    async with self.control_lock(vc.id):
                        current = await db.fetchone("SELECT owner_id FROM vm_channels WHERE channel_id=? AND guild_id=?", vc.id, i.guild.id)
                        if (mi.user.id != i.user.id or not mi.user.voice or mi.user.voice.channel != vc or
                                not current or current[0] != mi.user.id):
                            return await mi.response.send_message("Only the current channel owner can do that.", ephemeral=True)
                        if act == "limit":
                            n = int(vals[0]) if vals[0].isdigit() and int(vals[0]) <= 99 else 0
                            await vc.edit(user_limit=n)
                            text = f"User limit set to **{n or 'none'}**."
                        else:
                            name = vals[0].strip()
                            if not 1 <= len(name) <= 100:
                                return await mi.response.send_message(
                                    view=error("Choose a name from 1 to 100 characters."), ephemeral=True)
                            await vc.edit(name=name)
                            text = "Channel renamed."
                    await mi.response.send_message(text, ephemeral=True)
                return await i.response.send_modal(TextModal("Set Limit" if act == "limit" else "Rename Channel",
                                                             [("User limit (0-99)" if act == "limit" else "New name", None, False, True)], done))
            if act == "kick":
                others = [m for m in vc.members if m.id != i.user.id]
                if not others:
                    return await i.response.send_message("Nobody else is in your channel.", ephemeral=True)
                sel = ui.UserSelect(placeholder="Select a member to disconnect...")

                async def k(si):
                    async with self.control_lock(vc.id):
                        current = await db.fetchone("SELECT owner_id FROM vm_channels WHERE channel_id=? AND guild_id=?", vc.id, i.guild.id)
                        if (si.user.id != i.user.id or not si.user.voice or si.user.voice.channel != vc or
                                not current or current[0] != si.user.id):
                            return await si.response.send_message("Only the current channel owner can do that.", ephemeral=True)
                        target = sel.values[0]
                        if not isinstance(target, discord.Member) or target not in vc.members or target.id == si.user.id:
                            return await si.response.send_message("That member is not in your channel.", ephemeral=True)
                        await target.move_to(None)
                        await vc.set_permissions(target, connect=False)
                    await si.response.edit_message(content="Member disconnected.", view=None)
                sel.callback = k
                v = ui.View(timeout=60)
                v.add_item(sel)
                await i.response.send_message(view=v, ephemeral=True)


async def setup(bot):
    await bot.add_cog(VoiceMaster(bot))
