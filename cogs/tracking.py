import os
import time
import datetime
import discord
from aiohttp import web
from discord import ui
from discord.ext import commands, tasks
from cogs.help import show_usage
from utils import db
from utils.ui import error, success, box, info_view, VOTE_URL, WHITE

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
UTC = datetime.timezone.utc


def fmt_time(secs):
    h, r = divmod(int(secs), 3600)
    m, _ = divmod(r, 60)
    return f"{h}h {m}m"


class Tracking(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.invites: dict[int, dict[str, int]] = {}
        self.source_invite_times = {}
        self.voice_start: dict[tuple, float] = {}
        self.web_runner = None

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS invite_stats (guild_id INTEGER, user_id INTEGER, joins INTEGER DEFAULT 0, leaves INTEGER DEFAULT 0,
            fake INTEGER DEFAULT 0, bonus INTEGER DEFAULT 0, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS invited_by (guild_id INTEGER, user_id INTEGER, inviter_id INTEGER, code TEXT, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS message_stats (guild_id INTEGER, user_id INTEGER, total INTEGER DEFAULT 0, daily INTEGER DEFAULT 0,
            day_key TEXT, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS voice_stats (guild_id INTEGER, user_id INTEGER, total INTEGER DEFAULT 0, daily INTEGER DEFAULT 0, day_key TEXT,
            weekly INTEGER DEFAULT 0, week_key TEXT, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS reset_times (guild_id INTEGER PRIMARY KEY, daily_hour INTEGER DEFAULT 0, weekly_day INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS votes (user_id INTEGER PRIMARY KEY, total INTEGER DEFAULT 0, last INTEGER, notified INTEGER DEFAULT 1);
        """)
        await db.conn.commit()
        self.perks_loop.start()
        port = int(os.getenv("TOPGG_WEBHOOK_PORT") or 0)
        if port:  # top.gg vote webhook (optional)
            app = web.Application()
            app.router.add_post("/topgg", self.topgg)
            self.web_runner = web.AppRunner(app)
            await self.web_runner.setup()
            await web.TCPSite(self.web_runner, "0.0.0.0", port).start()

    async def cog_unload(self):
        self.perks_loop.cancel()
        if self.web_runner:
            await self.web_runner.cleanup()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    # ---------------- period keys (reset time ke hisaab se)
    async def keys(self, gid):
        r = await db.fetchone("SELECT daily_hour, weekly_day FROM reset_times WHERE guild_id=?", gid) or (0, 0)
        now = datetime.datetime.now(UTC)
        day = (now - datetime.timedelta(hours=r[0])).date()
        week_start = day - datetime.timedelta(days=(day.weekday() - r[1]) % 7)
        return day.isoformat(), week_start.isoformat()

    # ================= INVITES =================
    @commands.Cog.listener()
    async def on_ready(self):
        for g in self.bot.guilds:
            await self.cache_invites(g)

    async def cache_invites(self, g):
        try:
            self.invites[g.id] = {i.code: i.uses for i in await g.invites()}
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_invite_create(self, inv):
        self.invites.setdefault(inv.guild.id, {})[inv.code] = inv.uses

    @commands.Cog.listener()
    async def on_member_join(self, m: discord.Member):
        self.source_invite_times.pop((m.guild.id, m.id), None)
        old = self.invites.get(m.guild.id, {})
        try:
            new = await m.guild.invites()
        except discord.HTTPException:
            return
        self.invites[m.guild.id] = {i.code: i.uses for i in new}
        used = next((i for i in new if i.uses > old.get(i.code, 0)), None)
        if not used or not used.inviter:
            return
        fake = (discord.utils.utcnow() - m.created_at).days < 7  # 7 din se naya account = fake
        await db.execute("INSERT OR REPLACE INTO invited_by VALUES (?, ?, ?, ?)", m.guild.id, m.id, used.inviter.id, used.code)
        await db.execute("INSERT INTO invite_stats (guild_id, user_id, joins, fake) VALUES (?, ?, 1, ?) ON CONFLICT(guild_id, user_id) "
                         "DO UPDATE SET joins=joins+1, fake=fake+?", m.guild.id, used.inviter.id, int(fake), int(fake))

    @commands.Cog.listener()
    async def on_member_remove(self, m: discord.Member):
        r = await db.fetchone("SELECT inviter_id FROM invited_by WHERE guild_id=? AND user_id=?", m.guild.id, m.id)
        if r:
            await db.execute("UPDATE invite_stats SET leaves=leaves+1 WHERE guild_id=? AND user_id=?", m.guild.id, r[0])

    async def inv(self, gid, uid):
        r = await db.fetchone("SELECT joins, leaves, fake, bonus FROM invite_stats WHERE guild_id=? AND user_id=?", gid, uid) or (0, 0, 0, 0)
        return {"joins": r[0], "leaves": r[1], "fake": r[2], "bonus": r[3], "total": r[0] - r[1] - r[2] + r[3]}

    @commands.command(name="invites", extras={"perm": "None", "usage": "invites [@user]"})
    async def invites_cmd(self, ctx, user: discord.Member = None):
        """Show how many people someone invited."""
        user = user or ctx.author
        s = await self.inv(ctx.guild.id, user.id)
        await ctx.send(view=box(ui.TextDisplay(f"### {user.display_name}'s Invites\n**{s['total']}** invites\n"
                                               f"-# {s['joins']} joins • {s['leaves']} left • {s['fake']} fake • {s['bonus']} bonus")))

    @commands.command(name="inviter", extras={"perm": "None", "usage": "inviter [@user]"})
    async def inviter(self, ctx, user: discord.Member = None):
        """See who invited a member."""
        user = user or ctx.author
        r = await db.fetchone("SELECT inviter_id, code FROM invited_by WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        if not r:
            return await ctx.send(view=box(ui.TextDisplay(f"I don't know who invited **{user.display_name}**.")))
        entry = self.source_invite_times.get((ctx.guild.id, user.id))
        joined = getattr(user, 'joined_at', None)
        joined_at = int(joined.timestamp()) if joined is not None else (entry[2] if entry and entry[:2] == r else None)
        details = f"**{user.display_name}** was invited by <@{r[0]}> (code `{r[1]}`)."
        if joined_at is not None:
            details += f"\nJoined: <t:{joined_at}:R>"
        await ctx.send(view=box(ui.TextDisplay(details)))

    @commands.command(name="invited", extras={"perm": "None", "usage": "invited [@user]"})
    async def invited(self, ctx, user: discord.Member = None):
        """List members someone invited."""
        user = user or ctx.author
        rows = await db.fetchall("SELECT user_id FROM invited_by WHERE guild_id=? AND inviter_id=?", ctx.guild.id, user.id)
        body = "\n".join(f"`{n}.` <@{u}>" + ("" if ctx.guild.get_member(u) else " *(left)*") for n, (u,) in enumerate(rows[-30:], 1))
        await ctx.send(view=box(ui.TextDisplay(f"### Invited by {user.display_name} [{len(rows)}]\n{body or 'Nobody yet.'}")))

    @commands.command(name="inviteinfo", extras={"perm": "None", "usage": "inviteinfo <code>"})
    async def inviteinfo(self, ctx, code: str):
        """Info about an invite code."""
        try:
            i = await self.bot.fetch_invite(code.split("/")[-1], with_counts=True)
        except discord.HTTPException:
            return await ctx.send(view=error("That invite is invalid or expired."))
        e = discord.Embed(color=WHITE, title=f"Invite — {i.code}")
        if i.guild:
            e.add_field(name="Server", value=i.guild.name)
            e.add_field(name="Members", value=f"{i.approximate_member_count:,} ({i.approximate_presence_count:,} online)")
        e.add_field(name="Inviter", value=str(i.inviter) if i.inviter else "Unknown")
        e.add_field(name="Channel", value=getattr(i.channel, "name", "Unknown"))
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    async def _adjust(self, ctx, table, col, user, amount, label):
        await db.execute(f"INSERT INTO {table} (guild_id, user_id, {col}) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) "
                         f"DO UPDATE SET {col}=max(0, {col}+?)", ctx.guild.id, user.id, max(0, amount), amount)
        await ctx.send(view=success(f"{'Added' if amount >= 0 else 'Removed'} **{abs(amount)}** {label} {'to' if amount >= 0 else 'from'} **{user.display_name}**."))

    @commands.command(name="addinvites", extras={"perm": "Manage Server", "usage": "addinvites <@user> <amount>"})
    @commands.has_permissions(manage_guild=True)
    async def addinvites(self, ctx, user: discord.Member, amount: int):
        """Give bonus invites."""
        await self._adjust(ctx, "invite_stats", "bonus", user, amount, "invites")

    @commands.command(name="removeinvites", extras={"perm": "Manage Server", "usage": "removeinvites <@user> <amount>"})
    @commands.has_permissions(manage_guild=True)
    async def removeinvites(self, ctx, user: discord.Member, amount: int):
        """Remove invites (as negative bonus)."""
        await db.execute("INSERT INTO invite_stats (guild_id, user_id, bonus) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET bonus=bonus-?",
                         ctx.guild.id, user.id, -amount, amount)
        await ctx.send(view=success(f"Removed **{amount}** invites from **{user.display_name}**."))

    @commands.command(name="clearinvites", extras={"perm": "Manage Server", "usage": "clearinvites [@user]"})
    @commands.has_permissions(manage_guild=True)
    async def clearinvites(self, ctx, user: discord.Member = None):
        """Clear invites for a user (or everyone)."""
        if user:
            await db.execute("DELETE FROM invite_stats WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id)
        else:
            await db.execute("DELETE FROM invite_stats WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success(f"Cleared invites for **{user.display_name if user else 'everyone'}**."))

    @commands.command(name="resetmyinvites", extras={"perm": "None"})
    async def resetmyinvites(self, ctx):
        """Reset your own invite count."""
        await db.execute("DELETE FROM invite_stats WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        await ctx.send(view=success("Your invites have been reset."))

    @commands.command(name="invitesleaderboard", aliases=["ilb"], extras={"perm": "None"})
    async def invitesleaderboard(self, ctx):
        """Top inviters."""
        await self.lb_invites(ctx)

    # ================= MESSAGES =================
    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot:
            return
        day, _ = await self.keys(m.guild.id)
        await db.execute("INSERT INTO message_stats (guild_id, user_id, total, daily, day_key) VALUES (?, ?, 1, 1, ?) ON CONFLICT(guild_id, user_id) "
                         "DO UPDATE SET total=total+1, daily=CASE WHEN day_key=? THEN daily+1 ELSE 1 END, day_key=?", m.guild.id, m.author.id, day, day, day)

    @commands.command(name="messages", aliases=["msgs"], extras={"perm": "None", "usage": "messages [@user]"})
    async def messages(self, ctx, user: discord.Member = None):
        """Show message count."""
        user = user or ctx.author
        day, _ = await self.keys(ctx.guild.id)
        r = await db.fetchone("SELECT total, daily, day_key FROM message_stats WHERE guild_id=? AND user_id=?", ctx.guild.id, user.id) or (0, 0, None)
        await ctx.send(view=box(ui.TextDisplay(f"### {user.display_name}'s Messages\n**Total:** {r[0]:,}\n**Today:** {r[1] if r[2] == day else 0:,}")))

    @commands.command(name="addmessages", extras={"perm": "Manage Server", "usage": "addmessages <@user> <amount>"})
    @commands.has_permissions(manage_guild=True)
    async def addmessages(self, ctx, user: discord.Member, amount: int):
        """Add messages to a user."""
        await self._adjust(ctx, "message_stats", "total", user, amount, "messages")

    @commands.command(name="removemessages", extras={"perm": "Manage Server", "usage": "removemessages <@user> <amount>"})
    @commands.has_permissions(manage_guild=True)
    async def removemessages(self, ctx, user: discord.Member, amount: int):
        """Remove messages from a user."""
        await self._adjust(ctx, "message_stats", "total", user, -amount, "messages")

    @commands.command(name="clearmessages", extras={"perm": "Manage Server", "usage": "clearmessages [@user]"})
    @commands.has_permissions(manage_guild=True)
    async def clearmessages(self, ctx, user: discord.Member = None):
        """Clear message counts."""
        q, a = ("DELETE FROM message_stats WHERE guild_id=? AND user_id=?", (ctx.guild.id, user.id)) if user else ("DELETE FROM message_stats WHERE guild_id=?", (ctx.guild.id,))
        await db.execute(q, *a)
        await ctx.send(view=success(f"Cleared messages for **{user.display_name if user else 'everyone'}**."))

    @commands.command(name="resetmymessages", extras={"perm": "None"})
    async def resetmymessages(self, ctx):
        """Reset your own message count."""
        await db.execute("DELETE FROM message_stats WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        await ctx.send(view=success("Your messages have been reset."))

    # ================= VOICE =================
    async def add_voice(self, gid, uid, secs):
        if secs <= 0:
            return
        day, week = await self.keys(gid)
        await db.execute("INSERT INTO voice_stats (guild_id, user_id, total, daily, day_key, weekly, week_key) VALUES (?, ?, ?, ?, ?, ?, ?) "
                         "ON CONFLICT(guild_id, user_id) DO UPDATE SET total=total+?, daily=CASE WHEN day_key=? THEN daily+? ELSE ? END, day_key=?, "
                         "weekly=CASE WHEN week_key=? THEN weekly+? ELSE ? END, week_key=?",
                         gid, uid, secs, secs, day, secs, week, secs, day, secs, secs, day, week, secs, secs, week)

    @commands.Cog.listener()
    async def on_voice_state_update(self, m, b, a):
        if m.bot:
            return
        key = (m.guild.id, m.id)
        if b.channel and not a.channel and key in self.voice_start:
            await self.add_voice(m.guild.id, m.id, int(time.time() - self.voice_start.pop(key)))
        elif a.channel and not b.channel:
            self.voice_start[key] = time.time()

    async def voice_row(self, gid, uid):
        day, week = await self.keys(gid)
        r = await db.fetchone("SELECT total, daily, day_key, weekly, week_key FROM voice_stats WHERE guild_id=? AND user_id=?", gid, uid) or (0, 0, None, 0, None)
        live = int(time.time() - self.voice_start[(gid, uid)]) if (gid, uid) in self.voice_start else 0
        return r[0] + live, (r[1] if r[2] == day else 0) + live, (r[3] if r[4] == week else 0) + live

    @commands.command(name="vc", aliases=["voicetime"], extras={"perm": "None", "usage": "vc [@user]"})
    async def vc(self, ctx, user: discord.Member = None):
        """Show voice time."""
        user = user or ctx.author
        t, d, w = await self.voice_row(ctx.guild.id, user.id)
        await ctx.send(view=box(ui.TextDisplay(f"### {user.display_name}'s Voice Time\n**Total:** {fmt_time(t)}\n**Today:** {fmt_time(d)}\n**This week:** {fmt_time(w)}")))

    @commands.command(name="addvctime", extras={"perm": "Manage Server", "usage": "addvctime <@user> <minutes>"})
    @commands.has_permissions(manage_guild=True)
    async def addvctime(self, ctx, user: discord.Member, minutes: int):
        """Add voice time (minutes)."""
        await self.add_voice(ctx.guild.id, user.id, minutes * 60)
        await ctx.send(view=success(f"Added **{minutes}m** of voice time to **{user.display_name}**."))

    @commands.command(name="reducevctime", extras={"perm": "Manage Server", "usage": "reducevctime <@user> <minutes>"})
    @commands.has_permissions(manage_guild=True)
    async def reducevctime(self, ctx, user: discord.Member, minutes: int):
        """Reduce voice time (minutes)."""
        s = minutes * 60
        await db.execute("UPDATE voice_stats SET total=max(0,total-?), daily=max(0,daily-?), weekly=max(0,weekly-?) WHERE guild_id=? AND user_id=?",
                         s, s, s, ctx.guild.id, user.id)
        await ctx.send(view=success(f"Removed **{minutes}m** of voice time from **{user.display_name}**."))

    @commands.command(name="clearvoice", extras={"perm": "Manage Server", "usage": "clearvoice [@user]"})
    @commands.has_permissions(manage_guild=True)
    async def clearvoice(self, ctx, user: discord.Member = None):
        """Clear voice time."""
        q, a = ("DELETE FROM voice_stats WHERE guild_id=? AND user_id=?", (ctx.guild.id, user.id)) if user else ("DELETE FROM voice_stats WHERE guild_id=?", (ctx.guild.id,))
        await db.execute(q, *a)
        await ctx.send(view=success(f"Cleared voice time for **{user.display_name if user else 'everyone'}**."))

    @commands.command(name="resetmyvoice", extras={"perm": "None"})
    async def resetmyvoice(self, ctx):
        """Reset your own voice time."""
        await db.execute("DELETE FROM voice_stats WHERE guild_id=? AND user_id=?", ctx.guild.id, ctx.author.id)
        self.voice_start.pop((ctx.guild.id, ctx.author.id), None)
        await ctx.send(view=success("Your voice time has been reset."))

    # ================= RESET TIME =================
    @commands.group(name="setresettime", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def setresettime(self, ctx):
        """Set when daily/weekly voice stats reset."""
        await ctx.invoke(self.bot.get_command("help"), command="setresettime")

    @setresettime.command(name="dailyvoice", extras={"perm": "Manage Server", "usage": "setresettime dailyvoice <hour 0-23 UTC>"})
    @commands.has_permissions(manage_guild=True)
    async def rt_daily(self, ctx, hour: int):
        """Daily reset hour (UTC)."""
        if not 0 <= hour <= 23:
            return await show_usage(ctx)
        await db.execute("INSERT INTO reset_times (guild_id, daily_hour) VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET daily_hour=?", ctx.guild.id, hour, hour)
        await ctx.send(view=success(f"Daily stats will now reset at **{hour:02d}:00 UTC**."))

    @setresettime.command(name="weeklyvoice", extras={"perm": "Manage Server", "usage": "setresettime weeklyvoice <day>"})
    @commands.has_permissions(manage_guild=True)
    async def rt_weekly(self, ctx, day: str):
        """Weekly reset day."""
        if day.lower() not in DAYS:
            return await show_usage(ctx)
        d = DAYS.index(day.lower())
        await db.execute("INSERT INTO reset_times (guild_id, weekly_day) VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET weekly_day=?", ctx.guild.id, d, d)
        await ctx.send(view=success(f"Weekly stats will now reset every **{day.title()}**."))

    # ================= LEADERBOARDS =================
    async def _board(self, ctx, title, rows, fmt=lambda v: f"{v:,}"):
        medals = ["🥇", "🥈", "🥉"]
        body = "\n".join(f"{medals[n] if n < 3 else f'`{n + 1}.`'} <@{u}> — **{fmt(v)}**" for n, (u, v) in enumerate(rows[:10]))
        await ctx.send(view=box(ui.TextDisplay(f"## {title}\n{body or 'No data yet.'}\n-# {ctx.guild.name}")))

    @commands.group(name="leaderboard", aliases=["lb", "top"], invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def leaderboard(self, ctx):
        """Server leaderboards."""
        await ctx.invoke(self.bot.get_command("help"), command="leaderboard")

    @leaderboard.command(name="invites")
    async def lb_invites(self, ctx):
        """Top inviters."""
        rows = await db.fetchall("SELECT user_id, joins-leaves-fake+bonus AS t FROM invite_stats WHERE guild_id=? ORDER BY t DESC LIMIT 10", ctx.guild.id)
        await self._board(ctx, "Invites Leaderboard", rows)

    @leaderboard.command(name="messages")
    async def lb_messages(self, ctx):
        """Top chatters (all time)."""
        await self._board(ctx, "Messages Leaderboard", await db.fetchall("SELECT user_id, total FROM message_stats WHERE guild_id=? ORDER BY total DESC LIMIT 10", ctx.guild.id))

    @leaderboard.command(name="dailymessages")
    async def lb_dailymessages(self, ctx):
        """Top chatters today."""
        day, _ = await self.keys(ctx.guild.id)
        await self._board(ctx, "Daily Messages Leaderboard",
                          await db.fetchall("SELECT user_id, daily FROM message_stats WHERE guild_id=? AND day_key=? ORDER BY daily DESC LIMIT 10", ctx.guild.id, day))

    @leaderboard.command(name="voice")
    async def lb_voice(self, ctx):
        """Most voice time (all time)."""
        await self._board(ctx, "Voice Leaderboard", await db.fetchall("SELECT user_id, total FROM voice_stats WHERE guild_id=? ORDER BY total DESC LIMIT 10", ctx.guild.id), fmt_time)

    @leaderboard.command(name="dailyvoice")
    async def lb_dailyvoice(self, ctx):
        """Most voice time today."""
        day, _ = await self.keys(ctx.guild.id)
        await self._board(ctx, "Daily Voice Leaderboard",
                          await db.fetchall("SELECT user_id, daily FROM voice_stats WHERE guild_id=? AND day_key=? ORDER BY daily DESC LIMIT 10", ctx.guild.id, day), fmt_time)

    @leaderboard.command(name="weeklyvoice")
    async def lb_weeklyvoice(self, ctx):
        """Most voice time this week."""
        _, week = await self.keys(ctx.guild.id)
        await self._board(ctx, "Weekly Voice Leaderboard",
                          await db.fetchall("SELECT user_id, weekly FROM voice_stats WHERE guild_id=? AND week_key=? ORDER BY weekly DESC LIMIT 10", ctx.guild.id, week), fmt_time)

    @leaderboard.command(name="votes")
    async def lb_votes(self, ctx):
        """Top voters (top.gg)."""
        rows = await db.fetchall("SELECT user_id, total FROM votes ORDER BY total DESC LIMIT 50")
        rows = [r for r in rows if ctx.guild.get_member(r[0])]
        await self._board(ctx, "Votes Leaderboard", rows)

    @leaderboard.command(name="lvl", aliases=["level", "levels"])
    async def lb_lvl(self, ctx):
        """Top levels."""
        rows = await db.fetchall("SELECT user_id, level, total FROM levels WHERE guild_id=? ORDER BY total DESC LIMIT 10", ctx.guild.id)
        await self._board(ctx, "Level Leaderboard", [(u, (l, t)) for u, l, t in rows], lambda v: f"Level {v[0]} ({v[1]:,} XP)")

    # ================= TOP.GG VOTES =================
    async def topgg(self, request: web.Request):
        if request.headers.get("Authorization") != os.getenv("TOPGG_WEBHOOK_AUTH", ""):
            return web.Response(status=401)
        data = await request.json()
        uid = int(data.get("user", 0))
        if uid:
            await db.execute("INSERT INTO votes (user_id, total, last, notified) VALUES (?, 1, ?, 0) ON CONFLICT(user_id) "
                             "DO UPDATE SET total=total+1, last=?, notified=0", uid, int(time.time()), int(time.time()))
            try:
                user = await self.bot.fetch_user(uid)
                e = discord.Embed(color=WHITE, title="Thanks for Voting!", description="> Your special **vote** perks are now **active** for 12 hours!")
                e.set_footer(text="Thank You for Showing Trust In Our Bot :)", icon_url=self.bot.user.display_avatar.url)
                await user.send(embed=e)
            except discord.HTTPException:
                pass
        return web.Response(status=200)

    @tasks.loop(minutes=5)
    async def perks_loop(self):
        cutoff = int(time.time()) - 12 * 3600
        for (uid,) in await db.fetchall("SELECT user_id FROM votes WHERE notified=0 AND last<?", cutoff):
            await db.execute("UPDATE votes SET notified=1 WHERE user_id=?", uid)
            try:
                user = await self.bot.fetch_user(uid)
                e = discord.Embed(color=WHITE, title="Perks Expired", description="> Your special **vote** perks have **expired**, vote again to regain them!")
                e.set_footer(text="Thank You for Showing Trust In Our Bot :)", icon_url=self.bot.user.display_avatar.url)
                v = discord.ui.View()
                v.add_item(discord.ui.Button(label="Vote Now", url=VOTE_URL))
                await user.send(embed=e, view=v)
            except discord.HTTPException:
                pass

    @perks_loop.before_loop
    async def _before(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Tracking(bot))
