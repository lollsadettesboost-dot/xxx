import os
import re
import io
import time
import random
import asyncio
import datetime
import urllib.parse
import weakref
import sqlite3
from zoneinfo import available_timezones
from utils.timezones import normalize_zone, timezone_for
import aiohttp
import discord
from discord import ui
from discord.ext import commands, tasks
from cogs.help import show_usage
from utils import db, timeparse
from utils import emojis as E
from utils.ui import error, success, box, info_view, ACCENT, WHITE
from utils.components import panel

def human_dur(secs):
    """21 seconds / 3 minutes / 2 hours and 5 minutes / 1 day and 3 hours"""
    secs = max(int(secs), 1)
    units = [("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)]
    out = []
    for name, size in units:
        n, secs = divmod(secs, size)
        if n:
            out.append(f"{n} {name}{'s' if n != 1 else ''}")
        if len(out) == 2:
            break
    return " and ".join(out)


GROQ = os.getenv("GROQ_API_KEY", "")
MODELS = {"ask": os.getenv("AI_MODEL", "llama-3.3-70b-versatile"), "qwen": os.getenv("QWEN_MODEL", "qwen/qwen3-32b"),
          "reason": os.getenv("REASON_MODEL", "openai/gpt-oss-120b"), "vision": os.getenv("VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")}
OMDB = os.getenv("OMDB_KEY", "")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
TZS = sorted(available_timezones())
EIGHTBALL = ["It is certain.", "Without a doubt.", "Yes, definitely.", "You may rely on it.", "Most likely.", "Outlook good.", "Yes.",
             "Signs point to yes.", "Reply hazy, try again.", "Ask again later.", "Better not tell you now.", "Cannot predict now.",
             "Don't count on it.", "My reply is no.", "My sources say no.", "Outlook not so good.", "Very doubtful."]
SHERLOCK = {"GitHub": "https://github.com/{}", "Instagram": "https://www.instagram.com/{}/", "Twitter/X": "https://x.com/{}",
            "Reddit": "https://www.reddit.com/user/{}/about.json", "YouTube": "https://www.youtube.com/@{}", "TikTok": "https://www.tiktok.com/@{}",
            "Twitch": "https://www.twitch.tv/{}", "Steam": "https://steamcommunity.com/id/{}", "Pinterest": "https://www.pinterest.com/{}/",
            "SoundCloud": "https://soundcloud.com/{}", "Spotify": "https://open.spotify.com/user/{}", "Telegram": "https://t.me/{}",
            "Medium": "https://medium.com/@{}", "DeviantArt": "https://www.deviantart.com/{}", "GitLab": "https://gitlab.com/{}",
            "Replit": "https://replit.com/@{}", "Roblox": "https://www.roblox.com/user.aspx?username={}", "Chess.com": "https://api.chess.com/pub/player/{}",
            "Linktree": "https://linktr.ee/{}", "Patreon": "https://www.patreon.com/{}"}
FIXERS = [(r"(?:x|twitter)\.com/", "fxtwitter.com/"), (r"instagram\.com/", "ddinstagram.com/"), (r"tiktok\.com/", "tnktok.com/"),
          (r"reddit\.com/", "rxddit.com/"), (r"pixiv\.net/", "phixiv.net/"), (r"bsky\.app/", "bskx.app/")]


def zone_for(text):
    try:
        return normalize_zone(text)
    except (KeyError, ValueError):
        pass
    t = text.strip().replace(" ", "_").lower()
    for z in TZS:
        if z.lower() == t or z.lower().endswith("/" + t):
            return z
    return None


class AfkView(ui.LayoutView):
    def __init__(self, cog, ctx, reason, since, token):
        super().__init__(timeout=600)
        self.cog, self.guild_id, self.user_id = cog, ctx.guild.id, ctx.author.id
        self.reason, self.since, self.token = reason, since, token
        clean = discord.utils.escape_mentions(reason.replace('`', 'ˋ'))
        control = ui.Button(label='Clear AFK', emoji=E.UI_CLOSE, style=discord.ButtonStyle.secondary)
        control.callback = self.clear_afk
        self.add_item(ui.Container(ui.TextDisplay(f"{E.TICK} {ctx.author.mention} · **You're now AFK** with the status: `{clean}`"),
                                   ui.Separator(), ui.ActionRow(control), accent_colour=0x93DA6F))

    async def clear_afk(self, interaction):
        if interaction.guild_id != self.guild_id or interaction.user.id != self.user_id:
            return await interaction.response.send_message('This control belongs to the user who set AFK.', ephemeral=True)
        await interaction.response.defer()
        key = (self.guild_id, self.user_id)
        try:
            async with self.cog.afk_lock(key):
                if self.cog.afk.get(key) != (self.reason, self.since) or self.cog._afk_versions.get(key) is not self.token:
                    return await interaction.followup.send('This AFK session is no longer active.', ephemeral=True)
                await db.execute('DELETE FROM afk WHERE guild_id=? AND user_id=?', *key)
                self.cog.afk.pop(key, None)
                self.cog._afk_versions.pop(key, None)
        except sqlite3.Error:
            return await interaction.followup.send('Could not clear AFK. Please try again.', ephemeral=True)
        await interaction.edit_original_response(view=box(ui.TextDisplay("You're **no longer AFK**.")),
                                                 allowed_mentions=discord.AllowedMentions.none())


class Misc(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.session = None
        self.afk = {}  # (guild, user) -> (reason, since)
        self._afk_locks = weakref.WeakValueDictionary()
        self._afk_versions = {}

    def afk_lock(self, key):
        return self._afk_locks.setdefault(key, asyncio.Lock())

    async def cog_load(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30), headers=UA)
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS afk (guild_id INTEGER, user_id INTEGER, reason TEXT, since INTEGER, PRIMARY KEY (guild_id, user_id));
        CREATE TABLE IF NOT EXISTS todos (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT, created INTEGER);
        CREATE TABLE IF NOT EXISTS user_tz (user_id INTEGER PRIMARY KEY, zone TEXT);
        CREATE TABLE IF NOT EXISTS timers (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, channel_id INTEGER, name TEXT, end INTEGER, remaining INTEGER, paused INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, channel_id INTEGER, text TEXT, due INTEGER, link TEXT);
        """)
        columns = await db.fetchall("PRAGMA table_info(todos)")
        if not any(column[1] == "completed" for column in columns):
            await db.conn.execute("ALTER TABLE todos ADD COLUMN completed INTEGER NOT NULL DEFAULT 0")
        await db.conn.commit()
        for g, u, r, s in await db.fetchall("SELECT * FROM afk"):
            self.afk[(g, u)] = (r, s)
        self.ticker.start()

    async def cog_unload(self):
        self.ticker.cancel()
        if self.session:
            await self.session.close()

    async def jget(self, url, **kw):
        async with self.session.get(url, **kw) as r:
            return await r.json(content_type=None) if r.status < 400 else None

    async def tget(self, url, **kw):
        async with self.session.get(url, **kw) as r:
            return await r.text() if r.status < 400 else ""

    # ================= AI =================
    async def chat(self, model, messages, max_tokens=900):
        if not GROQ:
            raise RuntimeError("`GROQ_API_KEY` is not set in `.env`.")
        async with self.session.post("https://api.groq.com/openai/v1/chat/completions", headers={"Authorization": f"Bearer {GROQ}"},
                                     json={"model": model, "messages": messages, "max_tokens": max_tokens}) as r:
            d = await r.json(content_type=None)
        if "choices" not in d:
            raise RuntimeError((d.get("error") or {}).get("message", "AI request failed."))
        text = d["choices"][0]["message"]["content"] or ""
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()

    async def ai_reply(self, ctx, model, prompt, system="You are a helpful Discord bot assistant. Keep answers concise."):
        async with ctx.typing():
            try:
                ans = await self.chat(model, [{"role": "system", "content": system}, {"role": "user", "content": prompt}])
            except Exception as e:
                return await ctx.send(view=error(str(e)[:300]))
        await ctx.send(view=panel(ui.TextDisplay(ans[:3900] or "No answer."), ui.TextDisplay(f"-# {model}"), timeout=None))

    @commands.group(name="ai", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def ai(self, ctx):
        """AI tools."""
        await ctx.invoke(self.bot.get_command("help"), command="ai")

    @ai.command(name="ask", extras={"usage": "ai ask <question>"})
    async def ai_ask(self, ctx, *, question: str):
        """Ask the AI anything."""
        await self.ai_reply(ctx, MODELS["ask"], question)

    @ai.command(name="qwen", extras={"usage": "ai qwen <question>"})
    async def ai_qwen(self, ctx, *, question: str):
        """Ask the Qwen model."""
        await self.ai_reply(ctx, MODELS["qwen"], question)

    @ai.command(name="reason", extras={"usage": "ai reason <question>"})
    async def ai_reason(self, ctx, *, question: str):
        """Ask a reasoning model (better for maths/logic)."""
        await self.ai_reply(ctx, MODELS["reason"], question, "Think step by step, then give a clear final answer.")

    @ai.command(name="ocr", extras={"usage": "ai ocr (attach image)"})
    async def ai_ocr(self, ctx, url: str = None):
        """Read text from an image."""
        url = ctx.message.attachments[0].url if ctx.message.attachments else url
        ref = ctx.message.reference and ctx.message.reference.resolved
        if not url and isinstance(ref, discord.Message) and ref.attachments:
            url = ref.attachments[0].url
        if not url:
            return await show_usage(ctx)
        async with ctx.typing():
            try:
                text = await self.chat(MODELS["vision"], [{"role": "user", "content": [
                    {"type": "text", "text": "Extract all the text in this image exactly as written. Reply with only the text."},
                    {"type": "image_url", "image_url": {"url": url}}]}])
            except Exception as e:
                return await ctx.send(view=error(str(e)[:300]))
        await ctx.send(view=panel(ui.TextDisplay(f"### OCR Result\n```\n{text[:3800] or 'No text found.'}\n```"), timeout=None))

    @ai.command(name="tts", extras={"usage": "ai tts <text>"})
    async def ai_tts(self, ctx, *, text: str):
        """Turn text into speech (mp3)."""
        text = text[:200]
        async with self.session.get("https://translate.google.com/translate_tts", params={"ie": "UTF-8", "q": text, "tl": "en", "client": "tw-ob"}) as r:
            if r.status != 200:
                return await ctx.send(view=error("TTS failed, try again later."))
            data = await r.read()
        await ctx.send(file=discord.File(io.BytesIO(data), "tts.mp3"))

    @commands.command(name="recap", extras={"perm": "None", "usage": "recap [messages]"})
    @commands.cooldown(1, 30, commands.BucketType.channel)
    async def recap(self, ctx, amount: int = 100):
        """AI summary of recent chat."""
        msgs = [f"{m.author.display_name}: {m.content}" async for m in ctx.channel.history(limit=max(10, min(amount, 200))) if m.content and not m.author.bot]
        if not msgs:
            return await ctx.send(view=error("Nothing to recap."))
        await self.ai_reply(ctx, MODELS["ask"], "\n".join(reversed(msgs))[-12000:],
                            "Summarize this Discord chat in a few short bullet points: main topics, decisions and who said what. Be brief.")

    # ================= AFK =================
    @commands.command(name="afk", extras={"perm": "None", "usage": "afk [reason]"})
    @commands.guild_only()
    async def afk_cmd(self, ctx, *, reason: str = None):
        """Set yourself as AFK."""
        key = (ctx.guild.id, ctx.author.id)
        async with self.afk_lock(key):
            if reason is None and key in self.afk:
                await db.execute('DELETE FROM afk WHERE guild_id=? AND user_id=?', *key)
                self.afk.pop(key, None)
                self._afk_versions.pop(key, None)
                return await ctx.send(view=box(ui.TextDisplay("You're **no longer AFK**.")),
                                      allowed_mentions=discord.AllowedMentions.none())
            now = int(time.time())
            reason = (reason or 'AFK')[:200]
            await db.execute("INSERT OR REPLACE INTO afk VALUES (?, ?, ?, ?)", *key, reason, now)
            self.afk[key] = (reason, now)
            token = self._afk_versions[key] = object()
        await ctx.send(view=AfkView(self, ctx, reason, now, token), allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot:
            return
        key = (m.guild.id, m.author.id)
        context = await self.bot.get_context(m)
        is_afk_command = bool(context and context.command and context.command.qualified_name == 'afk')
        async with self.afk_lock(key):
            existing = self.afk.get(key)
            if existing and not is_afk_command:
                await db.execute("DELETE FROM afk WHERE guild_id=? AND user_id=?", *key)
                self.afk.pop(key, None)
                self._afk_versions.pop(key, None)
            else:
                existing = None
        if existing:
            _, since = existing
            try:
                await m.reply(view=box(ui.TextDisplay(f"{m.author.mention} · Welcome back, you were away for **{human_dur(time.time() - since)}**")),
                              delete_after=10, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass
        for u in m.mentions[:5]:
            if (a := self.afk.get((m.guild.id, u.id))) and u != m.author:
                try:
                    await m.reply(embed=discord.Embed(color=WHITE, description=f"{u.mention} has been away for **{human_dur(time.time() - a[1])}** with the reason: **{a[0]}**."),
                                  delete_after=15, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass

    # ================= TODO =================
    @commands.group(name="todo", invoke_without_command=True, extras={"perm": "None", "usage": "todo [add|remove|clear]"}, case_insensitive=True)
    async def todo(self, ctx):
        """Your personal to-do list."""
        rows = await db.fetchall("SELECT id, text, completed FROM todos WHERE user_id=? ORDER BY id", ctx.author.id)
        body = "\n".join(f"`{n}.` {'✅ ' if completed else ''}{t}" for n, (_, t, completed) in enumerate(rows, 1))
        await ctx.send(view=box(ui.TextDisplay(f"### 📝 {ctx.author.display_name}'s To-Do\n{body or 'Your list is empty. Use `todo add <task>`.'}")))

    @todo.command(name="list")
    async def todo_list(self, ctx):
        """Show your to-do list."""
        await self.todo(ctx)

    @todo.command(name="add", extras={"usage": "todo add <task>"})
    async def todo_add(self, ctx, *, task: str):
        """Add a task."""
        await db.execute("INSERT INTO todos (user_id, text, created) VALUES (?, ?, ?)", ctx.author.id, task[:200], int(time.time()))
        await ctx.send(view=success("Added to your to-do list."))

    @todo.command(name="remove", aliases=["done", "delete"], extras={"usage": "todo remove <number>"})
    async def todo_remove(self, ctx, number: int):
        """Remove a task."""
        rows = await db.fetchall("SELECT id FROM todos WHERE user_id=? ORDER BY id", ctx.author.id)
        if not 1 <= number <= len(rows):
            return await show_usage(ctx)
        await db.execute("DELETE FROM todos WHERE id=?", rows[number - 1][0])
        await ctx.send(view=success(f"Removed task **{number}**."))

    @todo.command(name="complete", extras={"usage": "todo complete <number>"})
    async def todo_complete(self, ctx, number: int):
        """Mark a task complete while keeping it in your list."""
        rows = await db.fetchall("SELECT id FROM todos WHERE user_id=? ORDER BY id", ctx.author.id)
        if not 1 <= number <= len(rows):
            return await show_usage(ctx)
        await db.execute("UPDATE todos SET completed=1 WHERE id=? AND user_id=?", rows[number - 1][0], ctx.author.id)
        await ctx.send(view=success(f"Marked task **{number}** as complete."))

    @todo.command(name="clear")
    async def todo_clear(self, ctx):
        """Clear your list."""
        await db.execute("DELETE FROM todos WHERE user_id=?", ctx.author.id)
        await ctx.send(view=success("Your to-do list has been cleared."))

    # ================= TIMEZONE =================
    @commands.group(name="timezone", aliases=["tz", "time"], invoke_without_command=True, extras={"perm": "None", "usage": "timezone [zone|@user]"}, case_insensitive=True)
    async def timezone(self, ctx, *, target: str = None):
        """See the time somewhere (or for a user)."""
        zone = None
        if target:
            try:
                user = await commands.UserConverter().convert(ctx, target)
                r = await db.fetchone("SELECT zone FROM user_tz WHERE user_id=?", user.id)
                if not r:
                    return await ctx.send(view=error(f"**{user.display_name}** hasn't set a timezone."))
                zone = r[0]
            except commands.BadArgument:
                zone = zone_for(target)
        else:
            r = await db.fetchone("SELECT zone FROM user_tz WHERE user_id=?", ctx.author.id)
            zone = r[0] if r else None
            if not zone:
                return await ctx.send(view=error("Set yours with `timezone set <city>` (e.g. `timezone set Kolkata`)."))
        if not zone:
            return await ctx.send(view=error("Unknown timezone. Try a city like `Kolkata`, `London` or `New_York`."))
        now = datetime.datetime.now(timezone_for(zone))
        await ctx.send(view=box(ui.TextDisplay(f"### 🕐 {zone}\n**{now.strftime('%I:%M %p')}** — {now.strftime('%A, %d %B %Y')}\n-# UTC{now.strftime('%z')}")))

    @timezone.command(name="set", extras={"usage": "timezone set <city>"})
    async def tz_set(self, ctx, *, city: str):
        """Save your timezone."""
        zone = zone_for(city)
        if not zone:
            return await ctx.send(view=error("Unknown timezone. Try a city like `Kolkata`, `London` or `New_York`."))
        await db.execute("INSERT OR REPLACE INTO user_tz VALUES (?, ?)", ctx.author.id, zone)
        await ctx.send(view=success(f"Your timezone is now **{zone}**."))

    # ================= TIMERS & REMINDERS =================
    @commands.group(name="timer", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def timer(self, ctx):
        """Start, pause, resume or end timers."""
        rows = await db.fetchall("SELECT name, end, remaining, paused FROM timers WHERE user_id=?", ctx.author.id)
        body = "\n".join(f"**{n}** — " + (f"paused ({remaining // 60}m left)" if p else f"ends <t:{e}:R>") for n, e, remaining, p in rows)
        await ctx.send(view=box(ui.TextDisplay(f"### ⏱️ Your Timers\n{body or 'No timers. Use `timer start <time> [name]`.'}")))

    async def _timer(self, ctx, name):
        q = "SELECT id, end, remaining, paused, name FROM timers WHERE user_id=?" + (" AND lower(name)=lower(?)" if name else "") + " ORDER BY id DESC"
        r = await db.fetchone(q, *((ctx.author.id, name) if name else (ctx.author.id,)))
        if not r:
            await ctx.send(view=error("No timer found."))
        return r

    @timer.command(name="start", extras={"usage": "timer start <time> [name]"})
    async def timer_start(self, ctx, duration: str, *, name: str = "Timer"):
        """Start a timer."""
        secs = timeparse.parse(duration)
        if not secs or secs > 30 * 86400:
            return await show_usage(ctx)
        end = int(time.time() + secs)
        await db.execute("INSERT INTO timers (user_id, channel_id, name, end, remaining) VALUES (?, ?, ?, ?, ?)", ctx.author.id, ctx.channel.id, name[:50], end, secs)
        await ctx.send(view=success(f"Timer **{name[:50]}** started — ends <t:{end}:R>."))

    @timer.command(name="pause", extras={"usage": "timer pause [name]"})
    async def timer_pause(self, ctx, *, name: str = None):
        """Pause a timer."""
        if (r := await self._timer(ctx, name)) and not r[3]:
            await db.execute("UPDATE timers SET paused=1, remaining=? WHERE id=?", max(0, r[1] - int(time.time())), r[0])
            await ctx.send(view=success(f"Timer **{r[4]}** paused."))

    @timer.command(name="resume", extras={"usage": "timer resume [name]"})
    async def timer_resume(self, ctx, *, name: str = None):
        """Resume a timer."""
        if (r := await self._timer(ctx, name)) and r[3]:
            end = int(time.time() + r[2])
            await db.execute("UPDATE timers SET paused=0, end=? WHERE id=?", end, r[0])
            await ctx.send(view=success(f"Timer **{r[4]}** resumed — ends <t:{end}:R>."))

    @timer.command(name="end", aliases=["stop", "cancel"], extras={"usage": "timer end [name]"})
    async def timer_end(self, ctx, *, name: str = None):
        """Cancel a timer."""
        if r := await self._timer(ctx, name):
            await db.execute("DELETE FROM timers WHERE id=?", r[0])
            await ctx.send(view=success(f"Timer **{r[4]}** ended."))

    @commands.group(name="reminder", aliases=["remind", "remindme"], invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def reminder(self, ctx, duration: str = None, *, text: str = None):
        """Reminders."""
        if duration and text:
            return await self.reminder_add(ctx, duration, text=text)
        await self.reminder_list(ctx)

    @reminder.command(name="add", extras={"usage": "reminder add <time> <text>"})
    async def reminder_add(self, ctx, duration: str, *, text: str):
        """Remind you about something later."""
        secs = timeparse.parse(duration)
        if not secs or secs > 365 * 86400:
            return await show_usage(ctx)
        due = int(time.time() + secs)
        await db.execute("INSERT INTO reminders (user_id, channel_id, text, due, link) VALUES (?, ?, ?, ?, ?)", ctx.author.id, ctx.channel.id, text[:500], due, ctx.message.jump_url)
        await ctx.send(view=success(f"I'll remind you <t:{due}:R>: {text[:200]}"))

    @reminder.command(name="list")
    async def reminder_list(self, ctx):
        """Your reminders."""
        rows = await db.fetchall("SELECT id, text, due FROM reminders WHERE user_id=? ORDER BY due", ctx.author.id)
        body = "\n".join(f"`#{i}` <t:{d}:R> — {t[:80]}" for i, t, d in rows)
        await ctx.send(view=box(ui.TextDisplay(f"### ⏰ Your Reminders\n{body or 'No reminders. Use `reminder add <time> <text>`.'}")))

    @commands.command(name="reminders")
    async def reminders(self, ctx):
        """List your reminders."""
        await self.reminder_list(ctx)

    @reminder.command(name="remove", aliases=["delete"], extras={"usage": "reminder remove <id>"})
    async def reminder_remove(self, ctx, rid: int):
        """Delete a reminder."""
        await db.execute("DELETE FROM reminders WHERE id=? AND user_id=?", rid, ctx.author.id)
        await ctx.send(view=success(f"Reminder `#{rid}` removed."))

    @tasks.loop(seconds=5)
    async def ticker(self):
        now = int(time.time())
        for tid, uid, ch, name, end in await db.fetchall("SELECT id, user_id, channel_id, name, end FROM timers WHERE paused=0 AND end<=?", now):
            await db.execute("DELETE FROM timers WHERE id=?", tid)
            e = discord.Embed(color=WHITE, description=f"Your timer **{name}** ended at <t:{end}:F>.")
            await self.notify(uid, ch, e)
        for rid, uid, ch, text, link in await db.fetchall("SELECT id, user_id, channel_id, text, link FROM reminders WHERE due<=?", now):
            await db.execute("DELETE FROM reminders WHERE id=?", rid)
            e = discord.Embed(color=WHITE, title="⏰ Reminder", description=f"{text}\n\n[Jump to message]({link})")
            await self.notify(uid, ch, e)

    async def notify(self, uid, channel_id, embed):
        try:
            user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
            await user.send(embed=embed)
        except discord.HTTPException:
            ch = self.bot.get_channel(channel_id)
            if ch:
                try:
                    await ch.send(f"<@{uid}>", embed=embed)
                except discord.HTTPException:
                    pass

    @ticker.before_loop
    async def _b(self):
        await self.bot.wait_until_ready()

    # ================= POLLS =================
    @commands.group(name="poll", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def poll(self, ctx):
        """Create native Discord polls."""
        await ctx.invoke(self.bot.get_command("help"), command="poll")

    @poll.command(name="create", extras={"usage": "poll create <question> | <option 1> | <option 2> ..."})
    @commands.guild_only()
    async def poll_create(self, ctx, *, text: str):
        """Create a poll (lasts 24h)."""
        parts = [p.strip() for p in text.split("|") if p.strip()]
        if len(parts) < 3:
            return await show_usage(ctx)
        p = discord.Poll(question=parts[0][:300], duration=datetime.timedelta(hours=24))
        for o in parts[1:11]:
            p.add_answer(text=o[:55])
        await ctx.send(poll=p)

    @poll.command(name="end", extras={"usage": "poll end <message_id>"})
    @commands.guild_only()
    async def poll_end(self, ctx, message_id: int):
        """End a poll early."""
        try:
            msg = await ctx.channel.fetch_message(message_id)
            await msg.end_poll()
        except (discord.HTTPException, AttributeError, discord.ClientException):
            return await ctx.send(view=error("Couldn't end that poll (it must be my poll in this channel)."))
        await ctx.send(view=success("Poll ended."))

    # ================= SEARCH & DISCOVERY =================
    @commands.command(name="github", aliases=["gh"], extras={"perm": "None", "usage": "github <user|user/repo>"})
    async def github(self, ctx, *, target: str):
        """Look up a GitHub user or repo."""
        if "/" in target:
            d = await self.jget(f"https://api.github.com/repos/{target}")
            if not d or "full_name" not in d:
                return await ctx.send(view=error("Repository not found."))
            e = discord.Embed(color=WHITE, title=d["full_name"], url=d["html_url"], description=d.get("description") or "")
            e.add_field(name="⭐ Stars", value=f"{d['stargazers_count']:,}")
            e.add_field(name="🍴 Forks", value=f"{d['forks_count']:,}")
            e.add_field(name="Language", value=d.get("language") or "—")
            e.set_thumbnail(url=d["owner"]["avatar_url"])
        else:
            d = await self.jget(f"https://api.github.com/users/{target}")
            if not d or "login" not in d:
                return await ctx.send(view=error("User not found."))
            e = discord.Embed(color=WHITE, title=d.get("name") or d["login"], url=d["html_url"], description=d.get("bio") or "")
            e.add_field(name="Repos", value=str(d["public_repos"]))
            e.add_field(name="Followers", value=f"{d['followers']:,}")
            e.add_field(name="Following", value=f"{d['following']:,}")
            e.set_thumbnail(url=d["avatar_url"])
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="imdb", aliases=["movie"], extras={"perm": "None", "usage": "imdb <title>"})
    async def imdb(self, ctx, *, title: str):
        """Look up a movie or show."""
        if not OMDB:
            return await ctx.send(view=error("`OMDB_KEY` is not set in `.env` (free key: omdbapi.com)."))
        d = await self.jget("https://www.omdbapi.com/", params={"t": title, "apikey": OMDB, "plot": "short"})
        if not d or d.get("Response") != "True":
            return await ctx.send(view=error("Nothing found."))
        e = discord.Embed(color=WHITE, title=f"{d['Title']} ({d['Year']})", url=f"https://www.imdb.com/title/{d['imdbID']}/", description=d.get("Plot"))
        for k in ("imdbRating", "Runtime", "Genre", "Director", "Actors", "Rated"):
            if d.get(k) and d[k] != "N/A":
                e.add_field(name=k.replace("imdbRating", "⭐ IMDb"), value=d[k][:1024])
        if d.get("Poster", "N/A") != "N/A":
            e.set_thumbnail(url=d["Poster"])
        await ctx.send(view=info_view(e), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="screenshot", aliases=["ss"], extras={"perm": "None", "usage": "screenshot <url>"})
    @commands.cooldown(1, 10, commands.BucketType.user)
    async def screenshot(self, ctx, url: str):
        """Screenshot a website."""
        if not url.startswith("http"):
            url = "https://" + url
        shot = f"https://image.thum.io/get/width/1280/crop/800/noanimate/{url}"
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"### 📸 {urllib.parse.urlparse(url).netloc}"), ui.MediaGallery(discord.MediaGalleryItem(media=shot)), accent_colour=ACCENT))
        await ctx.send(view=v)

    @commands.command(name="youtube", aliases=["yt"], extras={"perm": "None", "usage": "youtube <query>"})
    async def youtube(self, ctx, *, query: str):
        """Search YouTube."""
        try:
            import wavelink
            res = await wavelink.Playable.search(query, source=wavelink.TrackSource.YouTube)
        except Exception:
            res = None
        if not res or isinstance(res, list) is False and not hasattr(res, "__iter__"):
            return await ctx.send(view=error("YouTube search needs the music server (Lavalink) to be online."))
        items = list(res)[:5]
        if not items:
            return await ctx.send(view=error("No results found."))
        await ctx.send(view=box(ui.TextDisplay("### YouTube Results\n" + "\n".join(f"`{n}.` [{t.title[:70]}]({t.uri}) — {t.author}" for n, t in enumerate(items, 1)))))

    async def ddg_images(self, query):
        headers = {"User-Agent": "Mozilla/5.0"}
        html = await self.tget("https://duckduckgo.com/", params={"q": query, "iax": "images", "ia": "images"}, headers=headers)
        m = re.search(r"vqd=['\"]?([\d-]+)", html)
        if not m:
            return []
        d = await self.jget("https://duckduckgo.com/i.js", params={"q": query, "vqd": m.group(1), "o": "json", "p": "1"}, headers={**headers, "Referer": "https://duckduckgo.com/"})
        items = d.get('results') if isinstance(d, dict) else None
        if not isinstance(items, list):
            return []
        return [item['image'] for item in items if isinstance(item, dict) and isinstance(item.get('image'), str)
                and item['image'].startswith('http')]

    async def gallery(self, ctx, title, urls):
        if not urls:
            return await ctx.send(view=error("No images found."))
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"### {title}"), ui.MediaGallery(*[discord.MediaGalleryItem(media=u) for u in urls[:4]]), accent_colour=ACCENT))
        await ctx.send(view=v)

    @commands.command(name="pinterest", aliases=["pin"], extras={"perm": "None", "usage": "pinterest <query>"})
    async def pinterest(self, ctx, *, query: str):
        """Find Pinterest images."""
        urls = await self.ddg_images(f"{query} site:pinterest.com")
        await self.gallery(ctx, f"📌 Pinterest — {query[:50]}", random.sample(urls, min(4, len(urls))) if urls else [])

    @commands.command(name="define", aliases=["dict"], extras={"perm": "None", "usage": "define <word>"})
    async def define(self, ctx, *, word: str):
        """Dictionary definition."""
        d = await self.jget(f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(word)}")
        if not isinstance(d, list):
            return await ctx.send(view=error("No definition found."))
        entry = d[0]
        lines = []
        for m in entry["meanings"][:3]:
            for df in m["definitions"][:2]:
                lines.append(f"*{m['partOfSpeech']}* — {df['definition']}" + (f"\n> {df['example']}" if df.get("example") else ""))
        phon = entry.get("phonetic") or ""
        await ctx.send(view=box(ui.TextDisplay(f"### 📖 {entry['word']} {phon}\n" + "\n".join(lines)[:3800])))

    @commands.command(name="sherlock", extras={"perm": "None", "usage": "sherlock <username>"})
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def sherlock(self, ctx, username: str):
        """Find a username across popular sites."""
        if not re.fullmatch(r"[\w.-]{2,40}", username):
            return await show_usage(ctx)

        async def check(site, url):
            try:
                async with self.session.get(url.format(username), allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10)) as r:
                    return site, url.format(username).replace("/about.json", ""), r.status == 200
            except Exception:
                return site, url, False
        async with ctx.typing():
            res = await asyncio.gather(*(check(s, u) for s, u in SHERLOCK.items()))
        found = [f"[{s}]({u})" for s, u, ok in res if ok]
        await ctx.send(view=box(ui.TextDisplay(f"### 🔎 Sherlock — {username}\nFound on **{len(found)}/{len(SHERLOCK)}** sites:\n" + (", ".join(found) or "Nothing found.")
                                               + "\n-# Some sites block bots, so results may not be exact.")))

    @commands.command(name="lens", extras={"perm": "None", "usage": "lens (attach image or reply)"})
    async def lens(self, ctx, url: str = None):
        """Reverse image search."""
        ref = ctx.message.reference and ctx.message.reference.resolved
        url = (ctx.message.attachments[0].url if ctx.message.attachments else None) or url or \
              (ref.attachments[0].url if isinstance(ref, discord.Message) and ref.attachments else None)
        if not url:
            return await show_usage(ctx)
        q = urllib.parse.quote(url, safe="")
        r = ui.ActionRow()
        for label, link in (("Google Lens", f"https://lens.google.com/uploadbyurl?url={q}"), ("Yandex", f"https://yandex.com/images/search?rpt=imageview&url={q}"),
                            ("Bing", f"https://www.bing.com/images/search?view=detailv2&iss=sbi&q=imgurl:{q}"), ("TinEye", f"https://tineye.com/search?url={q}")):
            r.add_item(ui.Button(label=label, url=link))
        await ctx.send(view=panel(ui.TextDisplay("### 🔍 Reverse Image Search\nPick a search engine:"), r, timeout=None))

    @commands.group(name="search", invoke_without_command=True, extras={"perm": "None", "usage": "search <song> | search web/images/news <query>"}, case_insensitive=True)
    async def search(self, ctx, *, query: str):
        """Search a song to play (or use search web/images/news)."""
        music = self.bot.get_cog("Music")
        if not music:
            return await ctx.send(view=error("Music is not available."))
        await music.music_search(ctx, query)

    @search.command(name="web", extras={"usage": "search web <query>"})
    async def search_web(self, ctx, *, query: str):
        """Search the web."""
        html = await self.tget("https://html.duckduckgo.com/html/", params={"q": query})
        hits = re.findall(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', html, re.S)
        clean = lambda s: re.sub(r"<.*?>", "", s).replace("&amp;", "&").replace("&#x27;", "'").replace("&quot;", '"').strip()
        out = []
        for href, title, snip in hits[:5]:
            if "uddg=" in href:
                href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
            out.append(f"**[{clean(title)[:80]}]({href})**\n{clean(snip)[:150]}")
        await ctx.send(view=box(ui.TextDisplay(f"### {E.DDG} {query[:60]}\n" + ("\n\n".join(out) or "No results found."))))

    @search.command(name="images", aliases=["image", "img"], extras={"usage": "search images <query>"})
    async def search_images(self, ctx, *, query: str):
        """Search images."""
        await self.gallery(ctx, f"🖼️ {query[:60]}", await self.ddg_images(query))

    @search.command(name="news", extras={"usage": "search news <query>"})
    async def search_news(self, ctx, *, query: str):
        """Latest news headlines."""
        xml = await self.tget("https://news.google.com/rss/search", params={"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        items = re.findall(r"<item>.*?<title>(.*?)</title>.*?<link>(.*?)</link>.*?<pubDate>(.*?)</pubDate>", xml, re.S)[:6]
        body = "\n".join(f"• [{html_unescape(t)[:100]}]({l}) — {d[5:16]}" for t, l, d in items)
        await ctx.send(view=box(ui.TextDisplay(f"### 📰 News — {query[:60]}\n{body or 'No news found.'}")))

    # ================= MEDIA & FUN =================
    @commands.command(name="fix", aliases=["embedfix"], extras={"perm": "None", "usage": "fix <link>"})
    async def fix(self, ctx, url: str):
        """Fix social media embeds (Twitter/X, Instagram, TikTok, Reddit...)."""
        for pat, rep in FIXERS:
            if re.search(pat, url):
                fixed = re.sub(r"(https?://)(?:www\.|vm\.|vt\.)?" + pat, r"\1" + rep, url, count=1)
                return await ctx.send(fixed)
        await ctx.send(view=error("That link type isn't supported (Twitter/X, Instagram, TikTok, Reddit, Pixiv, Bluesky)."))

    @commands.command(name="8ball", aliases=["eightball"], extras={"perm": "None", "usage": "8ball <question>"})
    async def eightball(self, ctx, *, question: str):
        """Ask the magic 8-ball."""
        await ctx.send(view=box(ui.TextDisplay(f"🎱 **{question[:200]}**\n> {random.choice(EIGHTBALL)}")))


def html_unescape(s):
    import html
    return html.unescape(s)


async def setup(bot):
    await bot.add_cog(Misc(bot))
