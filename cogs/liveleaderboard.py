import discord
from discord import ui
from discord.ext import commands, tasks
from utils import db
from utils import emojis as E
from utils.ui import qembed, sep, error, ACCENT
from utils.checks import premium
from utils.components import finish, button, row, panel, header, Owned


class LiveLeaderboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.execute("CREATE TABLE IF NOT EXISTS live_lb (guild_id INTEGER PRIMARY KEY, channel_id INTEGER, message_id INTEGER, kind TEXT)")
        self.updater.start()

    async def cog_unload(self):
        self.updater.cancel()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def build(self, guild, kind):
        tr = self.bot.get_cog("Tracking")
        day, week = await tr.keys(guild.id) if tr else (None, None)
        if kind == "daily":
            rows = await db.fetchall("SELECT user_id, daily FROM message_stats WHERE guild_id=? AND day_key=? ORDER BY daily DESC LIMIT 10", guild.id, day)
        else:  # weekly/monthly ke liye total messages
            rows = await db.fetchall("SELECT user_id, total FROM message_stats WHERE guild_id=? ORDER BY total DESC LIMIT 10", guild.id)
        medals = ["🥇", "🥈", "🥉"]
        body = "\n".join(f"{medals[n] if n < 3 else f'`{n + 1}.`'} <@{u}> — **{v:,}** messages" for n, (u, v) in enumerate(rows)) or "No messages yet."
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"## {E.CATEGORY['LiveLeaderboard']} {'Daily' if kind == 'daily' else 'All-time'} Chat Leaderboard\n{body}"),
                                sep(), ui.TextDisplay(f"-# Updates every 5 minutes • {guild.name}"), accent_colour=ACCENT))
        return v

    @commands.group(name="liveleaderboard", aliases=["livelb"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def liveleaderboard(self, ctx):
        """Live updating chat leaderboards."""
        await ctx.invoke(self.bot.get_command("help"), command="liveleaderboard")

    @liveleaderboard.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    @premium("LIVELB_PREMIUM")
    async def llb_setup(self, ctx):
        """Post a live chat leaderboard in a channel."""
        s = Owned(ctx)
        st = {"ch": None, "kind": "daily"}

        def page():
            ch = ui.ChannelSelect(placeholder="Select a channel...", channel_types=[discord.ChannelType.text])
            kind = ui.Select(options=[discord.SelectOption(label="Daily messages", value="daily", default=st["kind"] == "daily"),
                                      discord.SelectOption(label="All-time messages", value="total", default=st["kind"] == "total")])

            async def c_cb(i):
                st["ch"] = ch.values[0].id
                await i.response.edit_message(view=page())

            async def k_cb(i):
                st["kind"] = kind.values[0]
                await i.response.edit_message(view=page())
            ch.callback, kind.callback = s.guard(c_cb), s.guard(k_cb)

            async def save(i):
                if not st["ch"]:
                    return await i.response.send_message("Select a channel first.", ephemeral=True)
                channel = i.guild.get_channel(st["ch"])
                msg = await channel.send(view=await self.build(i.guild, st["kind"]))
                await db.execute("INSERT OR REPLACE INTO live_lb VALUES (?, ?, ?, ?)", i.guild_id, channel.id, msg.id, st["kind"])
                await i.response.edit_message(view=panel(ui.TextDisplay(f"{E.TICK} | Live leaderboard has been set up in {channel.mention}.")))
            return panel(ui.TextDisplay(f"## LiveLeaderboard\n**Channel:** {('<#' + str(st['ch']) + '>') if st['ch'] else 'Not selected'}"),
                         sep(), row(ch), row(kind), row(button("Save", s.guard(save), discord.ButtonStyle.success)))
        await ctx.send(view=page())

    @liveleaderboard.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    @premium("LIVELB_PREMIUM")
    async def llb_reset(self, ctx):
        """Stop the live leaderboard."""
        await db.execute("DELETE FROM live_lb WHERE guild_id=?", ctx.guild.id)
        await ctx.send(embed=qembed("LiveLeaderboard configuration has been reset.", ctx.guild))

    @tasks.loop(minutes=5)
    async def updater(self):
        for gid, chid, mid, kind in await db.fetchall("SELECT guild_id, channel_id, message_id, kind FROM live_lb"):
            g = self.bot.get_guild(gid)
            ch = g and g.get_channel(chid)
            if not ch:
                continue
            try:
                msg = await ch.fetch_message(mid)
                await msg.edit(view=await self.build(g, kind))
            except discord.NotFound:
                await db.execute("DELETE FROM live_lb WHERE guild_id=?", gid)
            except discord.HTTPException:
                pass

    @updater.before_loop
    async def _b(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(LiveLeaderboard(bot))
