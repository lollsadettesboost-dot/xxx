"""Server activity dashboard with four tabs and selectable command periods."""
import time
import asyncio
import datetime
import logging
from collections import defaultdict
import discord
from discord import ui
from discord.ext import commands, tasks
from utils import db
from utils.ui import error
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
    def __init__(self, cog, ctx, period='1M'):
        super().__init__(ctx)
        self.cog, self.tab, self.period, self.busy = cog, "messages", period, False

    def build(self, fname):
        v = ui.View(timeout=300)
        for t, emoji in TABS:
            b = ui.Button(emoji=getattr(E, emoji), style=discord.ButtonStyle.primary if t == self.tab else discord.ButtonStyle.secondary, disabled=self.busy)

            def mk(t):
                async def cb(i):
                    self.tab = t
                    await self.refresh(i)
                return self.guard(cb)
            b.callback = mk(t)
            v.add_item(b)
        return v

    def caption(self):
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(self.ctx.guild.name))
        days = PERIODS[self.period][1]
        labels = {'messages': 'message analytics', 'overview': 'server overview',
                  'activity': f'activity over the last {days} days',
                  'membership': f'joins & leaves over the last {days} days'}
        return f'-# {name} · {labels[self.tab]}'

    async def image(self):
        data = await self.cog.collect(self.ctx.guild, self.period)
        buf = await asyncio.to_thread(statscard.render, self.tab, data)
        fname = f"stats_{self.tab}_{self.period}_{int(time.time())}.png"
        return fname, discord.File(buf, filename=fname)

    async def refresh(self, i):
        await i.response.defer()
        fname, f = await self.image()
        await i.message.edit(content=self.caption(), view=self.build(fname), attachments=[f],
                             allowed_mentions=discord.AllowedMentions.none())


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
        periods = await q('SELECT COALESCE(SUM(CASE WHEN day>=? THEN n ELSE 0 END),0), '
                          'COALESCE(SUM(CASE WHEN day>=? THEN n ELSE 0 END),0), '
                          'COALESCE(SUM(CASE WHEN day>=? THEN n ELSE 0 END),0) FROM st_msg WHERE guild_id=?',
                          day(0), day(6), day(29), g)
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
            "msgs": msgs, "msgs_total": total, "period_counts": dict(zip((1, 7, 30), periods)),
            "top_members": top_members, "top_channels": top_channels,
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
    async def stats(self, ctx, period: str = '1m'):
        """View server activity statistics for 1d, 7d, 30d or 90d."""
        period = {'1d': '1D', '7d': '7D', '30d': '1M', '1m': '1M', '90d': '3M', '3m': '3M'}.get(period.lower())
        if period is None:
            return await ctx.send(view=error('Choose a period: 1d, 7d, 30d or 90d.'))
        s = StatsView(self, ctx, period)
        async with ctx.typing():
            fname, f = await s.image()
        await ctx.send(content=s.caption(), view=s.build(fname), files=[f],
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(ServerStats(bot))
