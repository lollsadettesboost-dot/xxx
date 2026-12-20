import asyncio
import io
import random
import time
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, error, success, ACCENT, qembed
from utils.components import finish, button, row, panel, header, Owned, TextModal, confirm_view
from utils import levelup_card
from utils.banners import banner


def needed(level):  # agle level ke liye XP
    return 5 * level ** 2 + 50 * level + 100


async def cfg(gid):
    r = await db.fetchone("SELECT enabled, channel_id, style, message FROM leveling_config WHERE guild_id=?", gid)
    return {"enabled": bool(r[0]), "channel": r[1], "message": r[3]} if r else None


async def get_rank(gid, uid):
    r = await db.fetchone("SELECT level, xp, total FROM levels WHERE guild_id=? AND user_id=?", gid, uid)
    if not r:
        return 0, 0, 0, None
    pos = (await db.fetchone("SELECT COUNT(*) FROM levels WHERE guild_id=? AND total>?", gid, r[2]))[0] + 1
    return r[0], r[1], r[2], pos


async def build_card(bot, member, level, into, need, total, label="LEVEL REACHED"):
    """Wizley-style card: profile banner (or blurred avatar) background, avatar + decoration, level panel on the right.
    Returns BytesIO (PNG) or None if rendering failed."""
    async def grab(asset, size=None):
        if asset is None:
            return None
        try:
            return await (asset.replace(size=size, format="png") if size else asset).read()
        except Exception:
            try:
                return await asset.read()
            except Exception:
                return None

    user = None  # banner / decoration are only reliable on a freshly fetched user
    try:
        user = await bot.fetch_user(member.id)
    except discord.HTTPException:
        pass
    banner_asset = getattr(user, "banner", None)
    deco_asset = getattr(user, "avatar_decoration", None) or getattr(member, "avatar_decoration", None)
    avatar = await grab(member.display_avatar, 256)
    banner_png = await grab(banner_asset, 1024)
    deco = None
    if deco_asset is not None:
        try:
            deco = await deco_asset.read()
        except Exception:
            deco = None
    loop = asyncio.get_running_loop()
    try:
        png = await loop.run_in_executor(None, lambda: levelup_card.render(
            name=member.display_name, handle=member.name, guild_name=member.guild.name,
            level=level, into=into, need=need, total=total,
            avatar=avatar, banner=banner_png, decoration=deco, label=label))
    except Exception:
        import traceback
        traceback.print_exc()
        return None
    return io.BytesIO(png)


class Leveling(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cooldown = {}
        self.cache = {}

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS leveling_config (guild_id INTEGER PRIMARY KEY, enabled INTEGER, channel_id INTEGER, style TEXT, message TEXT);
        CREATE TABLE IF NOT EXISTS levels (guild_id INTEGER, user_id INTEGER, level INTEGER DEFAULT 0, xp INTEGER DEFAULT 0, total INTEGER DEFAULT 0, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS level_roles (guild_id INTEGER, level INTEGER, role_id INTEGER, PRIMARY KEY (guild_id, role_id));
        """)
        await db.conn.commit()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    @commands.command(name='setlevel')
    @commands.has_guild_permissions(administrator=True)
    async def setlevel(self, ctx, user: discord.Member, level: int):
        """Set a member's level and reset progress within it."""
        if not 0 <= level <= 10000:
            return await ctx.send(view=error('Choose a level between 0 and 10000.'))
        total = 5 * level * (level - 1) * (2 * level - 1) // 6 + 25 * level * (level - 1) + 100 * level
        await db.execute('INSERT INTO levels (guild_id, user_id, level, xp, total) VALUES (?, ?, ?, 0, ?) '
                         'ON CONFLICT(guild_id, user_id) DO UPDATE SET level=excluded.level, xp=0, total=excluded.total',
                         ctx.guild.id, user.id, level, total)
        await ctx.send(view=success(f'Level set to **{level}**.'))

    @commands.command(name='resetxp')
    @commands.has_guild_permissions(administrator=True)
    async def resetxp(self, ctx, user: discord.Member):
        """Reset a member's level and XP in this server."""
        await db.execute('DELETE FROM levels WHERE guild_id=? AND user_id=?', ctx.guild.id, user.id)
        await ctx.send(view=success('Member XP reset.'))

    @commands.command(name='xplb')
    async def xplb(self, ctx):
        """Show the level leaderboard."""
        tracking = self.bot.get_cog('Tracking')
        if not tracking:
            return await ctx.send(view=error('Leaderboard tools are unavailable.'))
        await tracking.lb_lvl.callback(tracking, ctx)

    async def _cfg(self, gid):
        if gid not in self.cache:
            self.cache[gid] = await cfg(gid)
        return self.cache[gid]

    @commands.group(name="leveling", aliases=["level", "levels"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def leveling(self, ctx):
        """XP-based leveling with rank cards and leaderboards."""
        await ctx.invoke(self.bot.get_command("help"), command="leveling")

    @leveling.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def lv_setup(self, ctx):
        """Set up and enable leveling."""
        s = Owned(ctx)
        st = {"channel": None}

        def page():
            sel = ui.ChannelSelect(placeholder="Select a channel", channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                                   default_values=[discord.Object(id=st["channel"])] if st["channel"] else [])

            async def pick(i):
                st["channel"] = sel.values[0].id
                await i.response.edit_message(view=page())
            sel.callback = s.guard(pick)

            async def confirm(i):
                # channel nahi chuna to level-up message usi channel mein jaata hai jahan user ne message kiya
                await db.execute("INSERT INTO leveling_config (guild_id, enabled, channel_id, style) VALUES (?, 1, ?, 'Default') "
                                 "ON CONFLICT(guild_id) DO UPDATE SET enabled=1, channel_id=excluded.channel_id", i.guild_id, st["channel"])
                self.cache.pop(i.guild_id, None)
                await finish(i, "Leveling setup completed successfully.")

            async def cancel(i):
                await finish(i, "Setup cancelled.")

            return panel(banner("leveling"), ui.TextDisplay("> Configure the leveling system for this server"), sep(), row(sel),
                         row(button("Confirm", s.guard(confirm), discord.ButtonStyle.success), button("Cancel", s.guard(cancel))))
        await ctx.send(view=page())

    async def _toggle(self, ctx, on):
        c = await cfg(ctx.guild.id)
        if not c:
            return await ctx.send(view=panel(ui.TextDisplay("### Not Configured\nRun `leveling setup` to configure leveling."), timeout=None))
        if c["enabled"] == on:
            return await ctx.send(view=panel(ui.TextDisplay(f"### Already {'Enabled' if on else 'Disabled'}\nLeveling is already {'active' if on else 'disabled'} for this server."), timeout=None))
        await db.execute("UPDATE leveling_config SET enabled=? WHERE guild_id=?", int(on), ctx.guild.id)
        self.cache.pop(ctx.guild.id, None)
        await ctx.send(view=success(f"Leveling has been **{'enabled' if on else 'disabled'}**."))

    @leveling.command(name="enable", aliases=['on'], extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def lv_enable(self, ctx):
        """Enable leveling."""
        await self._toggle(ctx, True)

    @leveling.command(name="disable", aliases=['off'], extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def lv_disable(self, ctx):
        """Disable leveling."""
        await self._toggle(ctx, False)

    @leveling.command(name="config", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def lv_config(self, ctx):
        """Manage level roles and the level-up message."""
        if not await cfg(ctx.guild.id):
            return await ctx.send(view=panel(ui.TextDisplay("### Not Configured\nRun `leveling setup` to configure leveling."), timeout=None))
        s = Owned(ctx)

        async def page():
            roles = await db.fetchall("SELECT level, role_id FROM level_roles WHERE guild_id=? ORDER BY level", ctx.guild.id)
            c = await cfg(ctx.guild.id)
            add = ui.RoleSelect(placeholder="Add a level role...")

            async def add_cb(i):
                role = add.values[0]

                async def done(mi, vals):
                    if not vals[0].isdigit():
                        return await mi.response.send_message("Level must be a number.", ephemeral=True)
                    await db.execute("INSERT OR REPLACE INTO level_roles VALUES (?, ?, ?)", mi.guild_id, int(vals[0]), role.id)
                    await mi.response.edit_message(view=await page())
                await i.response.send_modal(TextModal(f"Level for @{role.name}"[:45], [("Give this role at level", None, False, True)], done))
            add.callback = s.guard(add_cb)
            parts = [ui.TextDisplay("## Leveling Config\n**Level-up message:** " + (f"`{c['message']}`" if c["message"] else "Default") +
                                    "\n**Level Roles:**\n" + ("\n".join(f"Level **{l}** → <@&{r}>" for l, r in roles) or "None")), sep(), row(add)]
            if roles:
                rem = ui.Select(placeholder="Remove a level role...", options=[
                    discord.SelectOption(label=f"Level {l} — {getattr(ctx.guild.get_role(r), 'name', r)}", value=str(r)) for l, r in roles[:25]])

                async def rem_cb(i):
                    rid = int(rem.values[0])
                    await db.execute("DELETE FROM level_roles WHERE guild_id=? AND role_id=?", i.guild_id, rid)
                    await i.response.edit_message(view=await page())
                    await i.followup.send(view=success(f"<@&{rid}> has been removed from level roles."), ephemeral=True)
                rem.callback = s.guard(rem_cb)
                parts.append(row(rem))

            async def msg(i):
                async def done(mi, vals):
                    await db.execute("UPDATE leveling_config SET message=? WHERE guild_id=?", vals[0] or None, mi.guild_id)
                    self.cache.pop(mi.guild_id, None)
                    await mi.response.edit_message(view=await page())
                await i.response.send_modal(TextModal("Level-up Message", [("Message ({user.mention}, {level})", c["message"], True, False)], done))
            parts.append(row(button("Level-up Message", s.guard(msg))))
            return panel(*parts)
        await ctx.send(view=await page())

    @leveling.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def lv_reset(self, ctx):
        """Reset all leveling data."""
        async def yes(i):
            for t in ("leveling_config", "levels", "level_roles"):
                await db.execute(f"DELETE FROM {t} WHERE guild_id=?", i.guild_id)
            self.cache.pop(i.guild_id, None)
            await finish(i, "Leveling configuration has been reset.", ctx.guild)
        await ctx.send(view=confirm_view(ctx, "Do you really want to proceed with the reset?", "Confirm Reset", yes))

    @leveling.command(name="rank", aliases=["card"], extras={"perm": "None", "usage": "leveling rank [@user]"})
    async def lv_rank(self, ctx, user: discord.Member = None):
        """Show your rank card."""
        user = user or ctx.author
        level, xp, total, pos = await get_rank(ctx.guild.id, user.id)
        card = await build_card(self.bot, user, level, xp, needed(level), total, label=f"RANK #{pos:,}" if pos else "UNRANKED")
        if card is None:
            return await ctx.send(view=error("Could not render the rank card."))
        await ctx.send(file=discord.File(card, "rank.png"))

    @commands.command(name="rank", extras={"perm": "None", "usage": "rank [@user]"})
    async def rank_alias(self, ctx, user: discord.Member = None):
        """Show your rank card."""
        await self.lv_rank(ctx, user)

    # ---------------- XP engine
    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot:
            return
        c = await self._cfg(m.guild.id)
        if not c or not c["enabled"]:
            return
        key, now = (m.guild.id, m.author.id), time.time()
        if now - self.cooldown.get(key, 0) < 60:
            return
        self.cooldown[key] = now
        gain = random.randint(15, 25)
        await db.execute("INSERT INTO levels (guild_id, user_id, xp, total) VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, user_id) "
                         "DO UPDATE SET xp=xp+?, total=total+?", m.guild.id, m.author.id, gain, gain, gain, gain)
        level, xp, _, _ = await get_rank(m.guild.id, m.author.id)
        if xp < needed(level):
            return
        level, xp = level + 1, xp - needed(level)
        await db.execute("UPDATE levels SET level=?, xp=? WHERE guild_id=? AND user_id=?", level, xp, m.guild.id, m.author.id)
        roles = [m.guild.get_role(r) for (r,) in await db.fetchall("SELECT role_id FROM level_roles WHERE guild_id=? AND level<=?", m.guild.id, level)]
        roles = [r for r in roles if r and r not in m.author.roles and r < m.guild.me.top_role]
        if roles:
            try:
                await m.author.add_roles(*roles, reason=f"Reached level {level}")
            except discord.HTTPException:
                pass
        ch = m.guild.get_channel(c["channel"]) or m.channel
        text = (c["message"] or "{user.mention}").replace("{user.mention}", m.author.mention).replace("{level}", str(level))
        total = (await get_rank(m.guild.id, m.author.id))[2]
        card = await build_card(self.bot, m.author, level, xp, needed(level), total)
        try:
            if card is None:
                await ch.send(text)
            else:
                await ch.send(text, file=discord.File(card, "levelup.png"))
        except discord.HTTPException:
            pass


async def setup(bot):
    await bot.add_cog(Leveling(bot))
