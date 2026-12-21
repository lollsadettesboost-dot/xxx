"""`stats` - server activity dashboard (image card, 4 tabs + period select)."""
import time
import asyncio
import datetime
import logging
from collections import defaultdict
import discord
from discord import ui
from discord.ext import commands, tasks
from utils import db
from utils.ui import sep
from utils.components import Owned
from utils import statscard
from utils import emojis as E
from utils.rankcard import _avatar

PERIODS = {"1D": ("1D (1 Day)", 1), "7D": ("7D (1 Week)", 7), "1M": ("1M (1 Month)", 30), "3M": ("3M (3 Months)", 90)}
TABS = [("messages", "UI_STATS_CARD"), ("overview", "UI_STATS_OVERVIEW"),
        ("activity", "UI_STATS_GRAPH"), ("membership", "UI_STATS_MEMBERS")]


def day(offset=0):
    return (datetime.datetime.utcnow() - datetime.timedelta(days=offset)).strftime("%Y-%m-%d")


class StatsView(Owned):
    def __init__(self, cog, ctx):
        super().__init__(ctx)
        self.cog, self.tab, self.period, self.busy = cog, "messages", "7D", False

    def build(self, fname):
        sel = ui.Select(placeholder=PERIODS[self.period][0], options=[
            discord.SelectOption(label=l, value=k, default=k == self.period) for k, (l, _) in PERIODS.items()], disabled=self.busy)

        async def pick(i):
            self.period = sel.values[0]
            await self.refresh(i)
        sel.callback = self.guard(pick)
        r = ui.ActionRow()
        for t, emoji in TABS:
            b = ui.Button(emoji=getattr(E, emoji), style=discord.ButtonStyle.primary if t == self.tab else discord.ButtonStyle.secondary, disabled=self.busy)

            def mk(t):
                async def cb(i):
                    self.tab = t
                    await self.refresh(i)
                return self.guard(cb)
            b.callback = mk(t)
            r.add_item(b)
        v = ui.LayoutView(timeout=300)
        v.add_item(ui.Container(ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{fname}")), sep(), ui.ActionRow(sel), r, accent_colour=0xFFFFFF))
        return v

    async def image(self):
        data = await self.cog.collect(self.ctx.guild, self.period)
        buf = await asyncio.to_thread(statscard.render, self.tab, data)
        fname = f"stats_{self.tab}_{self.period}_{int(time.time())}.png"
        return fname, discord.File(buf, filename=fname)

    async def refresh(self, i):
        await i.response.defer()
        fname, f = await self.image()
        await i.message.edit(view=self.build(fname), attachments=[f])


class ServerStats(commands.Cog, name="Server Stats"):
    def __init__(self, bot):
        self.bot = bot
        self.buf = defaultdict(int)
        self.vc = {}
        self.conn = None
        self.flush_lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS st_msg (guild_id INTEGER, day TEXT, user_id INTEGER, channel_id INTEGER, n INTEGER DEFAULT 0, PRIMARY KEY (guild_id, day, user_id, channel_id));
        CREATE TABLE IF NOT EXISTS st_mem (guild_id INTEGER, day TEXT, joins INTEGER DEFAULT 0, leaves INTEGER DEFAULT 0, PRIMARY KEY (guild_id, day));
        CREATE TABLE IF NOT EXISTS st_voice (guild_id INTEGER, day TEXT, user_id INTEGER, secs INTEGER DEFAULT 0, PRIMARY KEY (guild_id, day, user_id));
        """)
        await db.conn.commit()
        self.conn = await db.open_connection()
        self.flush.start()

    async def cog_unload(self):
        task = self.flush.get_task()
        self.flush.cancel()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        if self.conn:
            await self.conn.close()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    @tasks.loop(seconds=30)
    async def flush(self):
        async with self.flush_lock:
            if not self.buf:
                return
            items, self.buf = self.buf, defaultdict(int)
            committed = False
            commit_task = None
            try:
                await self.conn.execute('BEGIN IMMEDIATE')
                await self.conn.executemany(
                    'INSERT INTO st_msg VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, day, user_id, channel_id) DO UPDATE SET n=n+?',
                    [(g, d, u, c, n, n) for (g, d, u, c), n in items.items()])
                commit_task = asyncio.create_task(self.conn.commit())
                await asyncio.shield(commit_task)
                committed = True
            except BaseException as exc:
                if commit_task and isinstance(exc, asyncio.CancelledError):
                    try:
                        await commit_task
                        committed = True
                    except Exception:
                        pass
                if not committed:
                    await self.conn.rollback()
                    for key, count in items.items():
                        self.buf[key] += count
                if db.is_busy_error(exc):
                    logging.warning('Statistics database busy; buffered counts will be retried.')
                    return
                raise

    # ---- collectors
    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if m.guild and not m.author.bot:
            self.buf[(m.guild.id, day(), m.author.id, m.channel.id)] += 1

    @commands.Cog.listener()
    async def on_member_join(self, m):
        await db.execute("INSERT INTO st_mem (guild_id, day, joins) VALUES (?, ?, 1) ON CONFLICT(guild_id, day) DO UPDATE SET joins=joins+1", m.guild.id, day())

    @commands.Cog.listener()
    async def on_member_remove(self, m):
        await db.execute("INSERT INTO st_mem (guild_id, day, leaves) VALUES (?, ?, 1) ON CONFLICT(guild_id, day) DO UPDATE SET leaves=leaves+1", m.guild.id, day())

    @commands.Cog.listener()
    async def on_voice_state_update(self, m, b, a):
        if m.bot:
            return
        key = (m.guild.id, m.id)
        if b.channel is None and a.channel is not None:
            self.vc[key] = time.time()
        elif b.channel is not None and a.channel is None:
            start = self.vc.pop(key, None)
            if start:
                await db.execute("INSERT INTO st_voice VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, day, user_id) DO UPDATE SET secs=secs+?",
                                 m.guild.id, day(), m.id, int(time.time() - start), int(time.time() - start))

    # ---- data
    async def collect(self, guild, period):
        await self.flush()
        days = PERIODS[period][1]
        cd = max(days, 7)  # chart kam se kam 7 din ka
        g, start, cstart = guild.id, day(days - 1), day(cd - 1)
        q = lambda s, *a: db.fetchone(s, *a)
        msgs = (await q("SELECT COALESCE(SUM(n),0) FROM st_msg WHERE guild_id=? AND day>=?", g, start))[0]
        total = (await q("SELECT COALESCE(SUM(n),0) FROM st_msg WHERE guild_id=?", g))[0]
        mem = await q("SELECT COALESCE(SUM(joins),0), COALESCE(SUM(leaves),0) FROM st_mem WHERE guild_id=? AND day>=?", g, start)
        voice = (await q("SELECT COALESCE(SUM(secs),0) FROM st_voice WHERE guild_id=? AND day>=?", g, start))[0]
        tm = await db.fetchall("SELECT user_id, SUM(n) s FROM st_msg WHERE guild_id=? AND day>=? GROUP BY user_id ORDER BY s DESC LIMIT 3", g, start)
        tc = await db.fetchall("SELECT channel_id, SUM(n) s FROM st_msg WHERE guild_id=? AND day>=? GROUP BY channel_id ORDER BY s DESC LIMIT 3", g, start)
        top_members = []
        for uid, n in tm:
            u = guild.get_member(uid)
            top_members.append((u.display_name if u else str(uid), n))
        top_channels = []
        for cid, n in tc:
            c = guild.get_channel(cid)
            top_channels.append((f"#{c.name}" if c else f"#{cid}", n))
        keys = [day(cd - 1 - i) for i in range(cd)]
        mrows = dict(await db.fetchall("SELECT day, SUM(n) FROM st_msg WHERE guild_id=? AND day>=? GROUP BY day", g, cstart))
        jrows = {d: (j, l) for d, j, l in await db.fetchall("SELECT day, joins, leaves FROM st_mem WHERE guild_id=? AND day>=?", g, cstart)}
        vrows = dict(await db.fetchall("SELECT day, SUM(secs) FROM st_voice WHERE guild_id=? AND day>=? GROUP BY day", g, cstart))
        icon = None
        if guild.icon:
            icon = await _avatar(guild.icon.replace(size=128, format="png").url)
        bot = self.bot.user
        return {
            "period": period, "days": days, "bot_name": bot.name, "bot_av": await _avatar(bot.display_avatar.replace(size=64, format="png").url),
            "guild_name": guild.name, "guild_icon": icon, "members": guild.member_count or 0, "created": guild.created_at.strftime("%Y-%m-%d"),
            "msgs": msgs, "msgs_total": total, "top_members": top_members, "top_channels": top_channels,
            "joins": mem[0], "leaves": mem[1], "voice": voice,
            "labels": [k[5:] if cd <= 31 else k for k in keys],
            "s_msgs": [mrows.get(k, 0) for k in keys],
            "s_mem": [sum(jrows.get(k, (0, 0))) for k in keys],
            "s_voice": [round(vrows.get(k, 0) / 60) for k in keys],
            "s_joins": [jrows.get(k, (0, 0))[0] for k in keys],
            "s_leaves": [jrows.get(k, (0, 0))[1] for k in keys],
        }

    @commands.command(name="stats", aliases=["serverstats"], extras={"perm": "None"})
    @commands.guild_only()
    async def stats(self, ctx):
        """View server activity statistics."""
        s = StatsView(self, ctx)
        async with ctx.typing():
            fname, f = await s.image()
        await ctx.send(view=s.build(fname), files=[f])


async def setup(bot):
    await bot.add_cog(ServerStats(bot))
