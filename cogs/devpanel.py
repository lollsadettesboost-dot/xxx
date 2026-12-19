"""Developer Panel (owner only). Open: ,devjsk  or  ,dev"""
import asyncio, collections, contextlib, copy, inspect, io, json, logging, os, platform, re, shlex, signal
import sqlite3, sys, tempfile, time, traceback, zipfile
from pathlib import Path

import aiohttp
import aiosqlite
import discord
import psutil
from discord import ui
from discord.ext import commands

from utils import db, emojis as E
from utils.ui import ACCENT, sep, box, success, error

DATA = Path("data")
RESTART_FILE = DATA / "restart.json"
EXEC_ON = os.getenv("ENABLE_DEV_EXEC", "true").lower() in ("1", "true", "yes", "on")
EXEC_CMDS = {"dev py", "dev pyi", "dev sh", "dev run", "dev sql", "dev sudo"}
TAG = re.compile(r"<(a?):([A-Za-z0-9_]{2,32}):(\d{15,21})>")
ID = re.compile(r"(?<!\d)\d{15,21}(?!\d)")
NOPING = discord.AllowedMentions.none()

# key: (title, description, [(syntax, help)])
CATS = {
    "info": ("Info & Status", "Stats, latency, system", [
        ("dev botinfo", "Bot statistics"), ("dev ping", "Latency"), ("dev uptime", "Uptime"),
        ("dev sys", "System info"), ("dev rtt", "Round-trip test")]),
    "control": ("Bot Control", "Restart, shutdown, presence, sync", [
        ("dev restart", "Restart and report time taken"), ("dev shutdown", "Shut down"),
        ("dev setgame <text>", "Change activity"), ("dev setstatus <status>", "online/idle/dnd/invisible"),
        ("dev sync", "Sync slash commands")]),
    "ext": ("Extensions", "Load, unload, reload cogs", [
        ("dev load <cog>", "Load"), ("dev unload <cog>", "Unload"),
        ("dev reload <cog|~>", "Reload one or all"), ("dev listcogs", "Cog status")]),
    "code": ("Code & Shell", "Python and shell", [
        ("dev py <code>", "Run Python"), ("dev pyi <expr>", "Inspect expression"),
        ("dev sh <cmd>", "Shell, 30s limit"), ("dev run <cmd>", "Host command, 5 min (pip works)")]),
    "db": ("Database", "Query the databases", [
        ("dev sql <query>", "SQL on hedwig.db"), ("dev dbinfo", "List DB files")]),
    "guild": ("Guild Tools", "Servers the bot is in", [
        ("dev guilds", "All servers"), ("dev guildinfo <id>", "Server info"), ("dev leaveserver <id>", "Leave"),
        ("dev generate invite <id> [hours]", "Create invite"), ("dev announce <msg>", "DM all server owners"),
        ("dev findguild <name>", "Search by name"), ("dev perms [id]", "Bot's permissions")]),
    "user": ("User Tools", "Users and developers", [
        ("dev userinfo <id>", "User lookup"), ("dev dm <id> <msg>", "DM a user"),
        ("dev developers", "List developers"), ("dev adddev <user>", "Primary only"),
        ("dev removedev <user>", "Primary only")]),
    "blacklist": ("Blacklist", "Block users and servers", [
        ("dev blacklist <id>", "Block a user"), ("dev unblacklist <id>", "Unblock"),
        ("dev blacklist list", "Blocked users"), ("dev blacklistserver <id>", "Block server and leave"),
        ("dev unblacklistserver <id>", "Unblock server"), ("dev blacklistserver list", "Blocked servers")]),
    "security": ("Security", "Antinuke and automod overview", [
        ("dev antinuke list", "Servers with antinuke on"), ("dev antinuke tables", "Antinuke DB tables"),
        ("dev automod rules", "Module usage"), ("dev automod badge", "Native AutoMod rule count")]),
    "emoji": ("Emoji Tools", "Application emojis", [
        ("dev get <emoji/id>...", "Upload emojis"), ("dev getall [guild_id]", "Upload a server's emojis"),
        ("dev emojis", "Emoji health"), ("dev emojis reload", "Reload emoji map")]),
    "misc": ("Misc", "Logs, backup, tasks", [
        ("dev logs [lines]", "Tail log"), ("dev backup", "DM a database zip"), ("dev clearcache", "Clear message cache"),
        ("dev tasks", "Asyncio tasks"), ("dev cancel <id>", "Cancel a task"), ("dev source <cmd>", "Command source"),
        ("dev sudo @user <cmd>", "Run as another user")]),
}


def redact(text):
    for k, v in os.environ.items():
        if any(x in k for x in ("TOKEN", "KEY", "PASSWORD", "AUTH", "SECRET")) and len(v) > 6:
            text = text.replace(v, "[REDACTED]")
    return text


def card(title, body):
    return box(ui.TextDisplay(f"### {title}"), sep(), ui.TextDisplay(body[:3800] or "-"))


def lines_of(pairs):
    return "\n".join(f"{E.ARROW} **{k}:** `{v}`" for k, v in pairs)


def backup_zip():
    buf, n = io.BytesIO(), 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf, tempfile.TemporaryDirectory() as tmp:
        for path in DATA.glob("*.db"):
            dst = Path(tmp) / path.name
            with contextlib.closing(sqlite3.connect(path)) as src, contextlib.closing(sqlite3.connect(dst)) as out:
                src.backup(out)
            zf.write(dst, path.name)
            n += 1
    buf.seek(0)
    return buf, n


class DevView(ui.LayoutView):
    """Buttons sirf developers ke liye; timeout par disable."""
    def __init__(self, bot, timeout=300):
        super().__init__(timeout=timeout)
        self.bot, self.message = bot, None

    async def interaction_check(self, i):
        if i.user.id in self.bot.owner_ids:
            return True
        await i.response.send_message("This panel isn't for you.", ephemeral=True)
        return False

    async def on_timeout(self):
        for item in self.walk_children():
            if isinstance(item, (ui.Button, ui.Select)):
                item.disabled = True
        if self.message:
            with contextlib.suppress(discord.HTTPException):
                await self.message.edit(view=self)


class Search(ui.Modal, title="Search Commands"):
    query = ui.TextInput(label="Command or keyword", max_length=40)

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    async def on_submit(self, i):
        self.panel.build("search", self.query.value.strip())
        await i.response.edit_message(view=self.panel)


class Panel(DevView):
    def __init__(self, bot, prefix):
        super().__init__(bot)
        self.prefix = prefix
        self.build("home")

    def build(self, page, query=""):
        self.clear_items()
        p = self.prefix

        def show(cmds):
            return "\n".join(f"{E.ARROW} `{p}{s}` — {d}" for s, d in cmds)

        find = ui.Button(label="Search", emoji=E.SEARCH)

        async def open_search(i):
            await i.response.send_modal(Search(self))
        find.callback = open_search

        if page == "home":
            dev = self.bot.get_command("dev")
            parts = [
                ui.Section(ui.TextDisplay(
                    f"## {E.DEV['control']} Developer Panel\n> Select a category below to explore developer commands."),
                    accessory=ui.Thumbnail(media=self.bot.user.display_avatar.url)),
                sep(),
                ui.TextDisplay(lines_of([("Prefix", p), ("Commands", len(set(dev.walk_commands()))),
                                         ("Categories", len(CATS)), ("Developers", len(self.bot.owner_ids))])),
                ui.ActionRow(find)]
        elif page == "search":
            q = query.lower()
            hits = [(s, d) for title, _, cmds in CATS.values() for s, d in cmds if q in f"{title} {s} {d}".lower()]
            safe = query.replace("`", "")
            parts = [ui.TextDisplay(f"### {E.SEARCH} Search · `{safe}`"), sep(),
                     ui.TextDisplay(show(hits[:15]) or "No commands matched."), ui.ActionRow(find)]
        else:
            title, desc, cmds = CATS[page]
            parts = [ui.TextDisplay(f"### {E.DEV[page]} {title}\n-# {desc}"), sep(), ui.TextDisplay(show(cmds))]

        opts = [discord.SelectOption(label="Home", value="home", default=page == "home")]
        opts += [discord.SelectOption(label=t, value=k, description=d, emoji=E.DEV[k], default=page == k)
                 for k, (t, d, _) in CATS.items()]
        sel = ui.Select(placeholder="Select a category...", options=opts)

        async def pick(i):
            self.build(sel.values[0])
            await i.response.edit_message(view=self)
        sel.callback = pick

        parts += [sep(), ui.ActionRow(sel), ui.TextDisplay("-# Owner only • Developer ID required")]
        self.add_item(ui.Container(*parts, accent_colour=ACCENT))


class Pages(DevView):
    def __init__(self, bot, title, lines, footer=""):
        super().__init__(bot, 180)
        self.title, self.lines, self.footer, self.page = title, lines, footer, 0
        self.total = max(1, (len(lines) + 9) // 10)
        self.build()

    def build(self):
        self.clear_items()
        body = "\n".join(self.lines[self.page * 10:self.page * 10 + 10]) or "Nothing here yet."
        parts = [ui.TextDisplay(f"### {self.title} [{len(self.lines)}]"), sep(), ui.TextDisplay(body), sep(),
                 ui.TextDisplay(f"-# Page {self.page + 1}/{self.total} {self.footer}")]
        if self.total > 1:
            row = ui.ActionRow()
            for label, target in (("«", 0), ("‹ Prev", self.page - 1), ("Next ›", self.page + 1), ("»", self.total - 1)):
                b = ui.Button(label=label, disabled=not 0 <= target < self.total or target == self.page)

                async def go(i, t=target):
                    self.page = t
                    self.build()
                    await i.response.edit_message(view=self)
                b.callback = go
                row.add_item(b)
            parts.append(row)
        self.add_item(ui.Container(*parts, accent_colour=ACCENT))


class DevPanel(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.last = None
        self.users, self.guilds = set(), set()
        self.primary = 0
        self.tasks = []

    # ---------- setup, access, blacklist ----------
    async def cog_load(self):
        await db.conn.executescript("""
            CREATE TABLE IF NOT EXISTS developers (user_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS bl_users (user_id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS bl_guilds (guild_id INTEGER PRIMARY KEY, name TEXT);""")
        # OWNER_IDS = who may use owner-only commands. The placeholder ID from .env.example is ignored.
        env = [int(x) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().isdigit() and int(x) != 123456789012345678]
        # The real owner of the bot application on Discord is always an owner too (so you can never lock yourself out).
        try:
            app = await self.bot.application_info()
            app_owner = app.team.owner_id if app.team else app.owner.id
        except Exception:
            app_owner = None
        owners = env + ([app_owner] if app_owner and app_owner not in env else [])
        self.primary = owners[0] if owners else 0
        extra = {r[0] for r in await db.fetchall("SELECT user_id FROM developers")}
        self.bot.owner_id = None
        self.bot.owner_ids = set(owners) | extra
        self.users = {r[0] for r in await db.fetchall("SELECT user_id FROM bl_users")}
        self.guilds = {r[0] for r in await db.fetchall("SELECT guild_id FROM bl_guilds")}
        self.bot.bl_users, self.bot.bl_guilds = self.users, self.guilds

        self._get_context = self.bot.get_context
        self._tree_check = self.bot.tree.interaction_check

        async def get_context(origin, /, **kw):
            ctx = await self._get_context(origin, **kw)
            if ctx.command and self.blocked(ctx.author, ctx.guild and ctx.guild.id):
                ctx.command = ctx.invoked_with = None
            return ctx

        async def tree_check(i):
            if self.blocked(i.user, i.guild_id):
                await i.response.send_message(view=error("You or this server are blacklisted."), ephemeral=True)
                return False
            return await self._tree_check(i)

        self.bot.get_context = get_context
        self.bot.tree.interaction_check = tree_check
        self.startup = asyncio.create_task(self.after_start())

    async def cog_unload(self):
        self.startup.cancel()
        self.bot.get_context = self._get_context
        self.bot.tree.interaction_check = self._tree_check

    def blocked(self, user, guild_id):
        return user.id not in self.bot.owner_ids and (user.id in self.users or guild_id in self.guilds)

    async def cog_check(self, ctx):
        if ctx.author.id not in self.bot.owner_ids:
            raise commands.NotOwner()
        return True

    async def cog_before_invoke(self, ctx):
        if not EXEC_ON and ctx.command.qualified_name in EXEC_CMDS:
            raise commands.DisabledCommand()

    async def after_start(self):
        await self.bot.wait_until_ready()
        if RESTART_FILE.exists():
            try:
                d = json.loads(RESTART_FILE.read_text())
                RESTART_FILE.unlink()
                view = card("Bot Restarted", f"{E.TICK} **{self.bot.user.name}** is back online.\n" + lines_of([
                    ("Restart time", f"{time.time() - d['at']:.1f}s"),
                    ("Latency", f"{self.bot.latency * 1000:.0f}ms"), ("Guilds", len(self.bot.guilds))]))
                ch = self.bot.get_channel(d["channel"]) or await self.bot.fetch_channel(d["channel"])
                await ch.get_partial_message(d["message"]).edit(view=view)
            except (OSError, ValueError, KeyError, discord.HTTPException):
                logging.exception("restart notice failed")
        for g in list(self.bot.guilds):
            if g.id in self.guilds:
                with contextlib.suppress(discord.HTTPException):
                    await g.leave()

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        banned = guild.id in self.guilds or (guild.owner_id in self.users and guild.owner_id not in self.bot.owner_ids)
        if not banned and guild.me.guild_permissions.view_audit_log:
            await asyncio.sleep(2)
            with contextlib.suppress(discord.HTTPException):
                async for a in guild.audit_logs(limit=5, action=discord.AuditLogAction.bot_add):
                    if a.target and a.target.id == self.bot.user.id:
                        banned = a.user.id in self.users and a.user.id not in self.bot.owner_ids
                        break
        if banned:
            with contextlib.suppress(discord.HTTPException):
                await guild.leave()

    # ---------- panel ----------
    async def panel(self, ctx):
        prefix = ctx.prefix if not ctx.prefix.startswith("<@") else os.getenv("DEFAULT_PREFIX", ",")
        view = Panel(self.bot, prefix)
        view.message = await ctx.send(view=view, allowed_mentions=NOPING)

    @commands.command(name="devjsk", hidden=True)
    async def devjsk(self, ctx):
        """Developer panel."""
        await self.panel(ctx)

    @commands.group(name="dev", hidden=True, invoke_without_command=True, case_insensitive=True)
    async def dev(self, ctx):
        """Developer commands."""
        await self.panel(ctx)

    async def paged(self, ctx, title, lines, footer=""):
        v = Pages(self.bot, title, lines, footer)
        v.message = await ctx.send(view=v, allowed_mentions=NOPING)

    async def output(self, ctx, title, text, lang="py"):
        text = redact(str(text)).replace("```", "'''")[-11000:] or "No output"
        for n in range(0, len(text), 3700):
            await ctx.send(view=card(title, f"```{lang}\n{text[n:n + 3700]}\n```"), allowed_mentions=NOPING)

    # ---------- code & shell ----------
    def env(self, ctx):
        return {"bot": self.bot, "ctx": ctx, "guild": ctx.guild, "channel": ctx.channel, "author": ctx.author,
                "message": ctx.message, "discord": discord, "commands": commands, "asyncio": asyncio,
                "db": db, "_": self.last}

    @staticmethod
    def clean(code):
        if code.startswith("```") and code.endswith("```"):
            return "\n".join(code.split("\n")[1:-1])
        return code.strip("` \n")

    @dev.command(name="py", aliases=["eval"])
    async def dev_py(self, ctx, *, code: str):
        env, out = self.env(ctx), io.StringIO()
        src = "async def __run():\n" + "\n".join("  " + x for x in self.clean(code).splitlines())
        try:
            exec(compile(src, "<dev>", "exec"), env)
            with contextlib.redirect_stdout(out):
                ret = await env["__run"]()
        except Exception:
            return await self.output(ctx, "Exception", out.getvalue() + traceback.format_exc())
        if ret is not None:
            self.last = ret
        await self.output(ctx, "Python Output", out.getvalue() + ("" if ret is None else str(ret)))

    @dev.command(name="pyi")
    async def dev_pyi(self, ctx, *, code: str):
        try:
            r = eval(self.clean(code), self.env(ctx))
            text = f"Type: {type(r).__name__}\nValue: {r!r}\nMRO: {[c.__name__ for c in type(r).__mro__]}"
        except Exception:
            text = traceback.format_exc()
        await self.output(ctx, "Inspect", text)

    async def shell(self, ctx, cmd, limit):
        proc = await asyncio.create_subprocess_shell(
            cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        start = time.monotonic()
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), limit)
        except asyncio.TimeoutError:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)  # child processes bhi band
            else:
                proc.kill()
            await proc.wait()
            return await ctx.send(view=error(f"Timed out after {limit}s and was killed."))
        await self.output(ctx, f"Exit {proc.returncode} · {time.monotonic() - start:.1f}s",
                          out.decode(errors="replace").strip(), "sh")

    @dev.command(name="sh")
    async def dev_sh(self, ctx, *, cmd: str):
        await self.shell(ctx, self.clean(cmd), 30)

    @dev.command(name="run")
    async def dev_run(self, ctx, *, cmd: str):
        cmd = self.clean(cmd)
        first, _, rest = cmd.partition(" ")
        if first in ("pip", "pip3"):
            cmd = f"{shlex.quote(sys.executable)} -m pip {rest}"
        async with ctx.typing():
            await self.shell(ctx, cmd, 300)

    # ---------- info ----------
    def uptime_text(self):
        s = int(time.time() - psutil.Process().create_time())
        return f"{s // 86400}d {s % 86400 // 3600}h {s % 3600 // 60}m {s % 60}s"

    @dev.command(name="botinfo")
    async def dev_botinfo(self, ctx):
        b = self.bot
        await ctx.send(view=card("Bot Statistics", lines_of([
            ("Bot", b.user), ("ID", b.user.id), ("Guilds", len(b.guilds)),
            ("Members", f"{sum(g.member_count or 0 for g in b.guilds):,}"),
            ("Text channels", sum(len(g.text_channels) for g in b.guilds)),
            ("Voice channels", sum(len(g.voice_channels) for g in b.guilds)),
            ("Commands", len(b.commands)), ("Cogs", len(b.cogs)), ("Latency", f"{b.latency * 1000:.0f}ms"),
            ("Uptime", self.uptime_text()), ("RAM", f"{psutil.Process().memory_info().rss / 1048576:.1f} MB"),
            ("CPU", f"{psutil.cpu_percent(0.2)}%"), ("Python", platform.python_version()),
            ("discord.py", discord.__version__)])))

    @dev.command(name="ping")
    async def dev_ping(self, ctx):
        t = time.perf_counter()
        m = await ctx.send(view=card("Ping", "Measuring..."))
        rest = (time.perf_counter() - t) * 1000
        await m.edit(view=card("Pong!", lines_of([
            ("Websocket", f"{self.bot.latency * 1000:.0f}ms"), ("REST", f"{rest:.0f}ms")])))

    @dev.command(name="uptime")
    async def dev_uptime(self, ctx):
        await ctx.send(view=card("Uptime", f"`{self.uptime_text()}`"))

    @dev.command(name="sys")
    async def dev_sys(self, ctx):
        mem, disk = psutil.virtual_memory(), psutil.disk_usage(".")
        await ctx.send(view=card("System", lines_of([
            ("OS", f"{platform.system()} {platform.release()}"),
            ("CPU", f"{psutil.cpu_percent(0.2)}% ({psutil.cpu_count()} cores)"),
            ("RAM", f"{mem.used // 1048576}/{mem.total // 1048576} MB"),
            ("Disk", f"{disk.used / 2**30:.1f}/{disk.total / 2**30:.1f} GB"), ("PID", os.getpid())])))

    @dev.command(name="rtt")
    async def dev_rtt(self, ctx):
        m, res = await ctx.send(view=card("RTT", "Measuring...")), []
        for n in range(5):
            t = time.perf_counter()
            await m.edit(view=card("RTT", f"Sample {n + 1}/5"))
            res.append(round((time.perf_counter() - t) * 1000))
            await asyncio.sleep(0.3)
        await m.edit(view=card("RTT Results", lines_of([
            ("Samples", res), ("Average", f"{sum(res) / 5:.0f}ms"), ("Min/Max", f"{min(res)}/{max(res)}ms")])))

    # ---------- control ----------
    @dev.command(name="restart", aliases=["reboot"])
    async def dev_restart(self, ctx):
        m = await ctx.send(view=card("Restarting", f"{E.LOADING} Bot is restarting..."))
        DATA.mkdir(exist_ok=True)
        RESTART_FILE.write_text(json.dumps({"channel": ctx.channel.id, "message": m.id, "at": time.time()}))
        self.bot.restart_requested = True  # main.py process dobara start karta hai
        await self.bot.close()

    @dev.command(name="shutdown")
    async def dev_shutdown(self, ctx):
        await ctx.send(view=card("Shutting Down", "Goodbye."))
        await self.bot.close()

    @dev.command(name="setgame")
    async def dev_setgame(self, ctx, *, text: str):
        await self.bot.change_presence(activity=discord.CustomActivity(name=text))
        await ctx.send(view=success("Activity updated."))

    @dev.command(name="setstatus")
    async def dev_setstatus(self, ctx, status: str):
        names = {"online": "online", "idle": "idle", "dnd": "dnd", "invis": "invisible", "invisible": "invisible"}
        if status.lower() not in names:
            return await ctx.send(view=error("Use: online, idle, dnd, invisible"))
        await self.bot.change_presence(status=discord.Status(names[status.lower()]), activity=ctx.guild and ctx.guild.me.activity)
        await ctx.send(view=success(f"Status set to `{status}`."))

    @dev.command(name="sync")
    async def dev_sync(self, ctx):
        await ctx.send(view=success(f"Synced `{len(await self.bot.tree.sync())}` slash commands."))

    # ---------- extensions ----------
    async def ext(self, ctx, action, names):
        ok, bad = 0, []
        for n in names:
            n = n if n.startswith("cogs.") else f"cogs.{n}"
            try:
                await getattr(self.bot, f"{action}_extension")(n)
                ok += 1
            except Exception as ex:
                bad.append(f"{E.CROSS} `{n}`: {redact(str(ex))[:150]}")
        await ctx.send(view=card(f"{action.title()} cogs", f"{E.TICK} Done: `{ok}`\n" + "\n".join(bad[:10])))

    @dev.command(name="load")
    async def dev_load(self, ctx, cog: str):
        await self.ext(ctx, "load", [cog])

    @dev.command(name="unload")
    async def dev_unload(self, ctx, cog: str):
        if cog.removeprefix("cogs.") == "devpanel":
            return await ctx.send(view=error("The dev panel can't unload itself. Use reload."))
        await self.ext(ctx, "unload", [cog])

    @dev.command(name="reload")
    async def dev_reload(self, ctx, cog: str = "~"):
        await self.ext(ctx, "reload", list(self.bot.extensions) if cog == "~" else [cog])

    @dev.command(name="listcogs")
    async def dev_listcogs(self, ctx):
        files = {f"cogs.{p.stem}" for p in Path("cogs").glob("*.py") if not p.stem.startswith("_")}
        await self.paged(ctx, "Cogs", [f"{E.TICK if f in self.bot.extensions else E.CROSS} `{f}`" for f in sorted(files)])

    # ---------- database ----------
    @dev.command(name="sql")
    async def dev_sql(self, ctx, *, query: str):
        try:
            async with aiosqlite.connect(db.DB_PATH) as c:
                async with c.execute(self.clean(query)) as cur:
                    if cur.description:
                        rows = [[d[0] for d in cur.description]] + list(await cur.fetchmany(20))
                        text = "\n".join(" | ".join(map(str, r)) for r in rows)
                    else:
                        text = f"OK. Rows affected: {cur.rowcount}"
                await c.commit()
        except Exception as ex:
            text = f"SQL Error: {ex}"
        await self.output(ctx, "SQL Result", text, "")

    @dev.command(name="dbinfo")
    async def dev_dbinfo(self, ctx):
        await self.paged(ctx, "Databases", [f"{E.ARROW} `{f.name}` — {f.stat().st_size / 1024:.1f} KB" for f in DATA.glob("*.db")])

    # ---------- guilds ----------
    def guild_line(self, g):
        return f"{E.ARROW} `{g.id}` — **{discord.utils.escape_markdown(g.name)[:40]}** ({g.member_count or 0})"

    def by_size(self, guilds):
        return [self.guild_line(g) for g in sorted(guilds, key=lambda g: g.member_count or 0, reverse=True)]

    @dev.command(name="guilds")
    async def dev_guilds(self, ctx):
        await self.paged(ctx, "Guilds", self.by_size(self.bot.guilds))

    @dev.command(name="findguild", aliases=["gsearch", "fg"])
    async def dev_findguild(self, ctx, *, name: str):
        await self.paged(ctx, "Matches", self.by_size([g for g in self.bot.guilds if name.lower() in g.name.lower()]))

    async def guild_or_error(self, ctx, gid):
        g = self.bot.get_guild(gid) if gid else ctx.guild
        if not g:
            await ctx.send(view=error("Server not found."))
        return g

    @dev.command(name="guildinfo")
    async def dev_guildinfo(self, ctx, guild_id: int):
        if g := await self.guild_or_error(ctx, guild_id):
            await ctx.send(view=card(discord.utils.escape_markdown(g.name), lines_of([
                ("ID", g.id), ("Owner", g.owner_id), ("Members", g.member_count), ("Text", len(g.text_channels)),
                ("Voice", len(g.voice_channels)), ("Roles", len(g.roles)), ("Boosts", g.premium_subscription_count),
                ("Created", g.created_at.date())])))

    @dev.command(name="leaveserver")
    async def dev_leaveserver(self, ctx, guild_id: int):
        if g := await self.guild_or_error(ctx, guild_id):
            await ctx.send(view=success(f"Leaving `{g.id}`."))
            await g.leave()

    @dev.group(name="generate", aliases=["gen"], invoke_without_command=True, case_insensitive=True)
    async def dev_generate(self, ctx):
        await ctx.send(view=card("Generate", "`dev generate invite <server_id> [hours]`"))

    @dev_generate.command(name="invite", aliases=["inv"])
    async def dev_invite(self, ctx, guild_id: int, hours: int = 24):
        if not (g := await self.guild_or_error(ctx, guild_id)):
            return
        if not 0 <= hours <= 168:
            return await ctx.send(view=error("Hours must be 0 (never) to 168."))
        for ch in [c for c in g.text_channels if c.permissions_for(g.me).create_instant_invite][:6]:
            with contextlib.suppress(discord.HTTPException):
                inv = await ch.create_invite(max_age=hours * 3600, unique=True, reason=f"Dev invite by {ctx.author.id}")
                return await ctx.send(view=card("Invite", inv.url))
        await ctx.send(view=error("Couldn't create an invite there."))

    @dev.command(name="announce")
    async def dev_announce(self, ctx, *, message: str):
        ok = fail = 0
        view = card(f"Announcement from {self.bot.user.name}", message)
        for uid in {g.owner_id for g in self.bot.guilds}:
            try:
                await (self.bot.get_user(uid) or await self.bot.fetch_user(uid)).send(view=view)
                ok += 1
            except discord.HTTPException:
                fail += 1
            await asyncio.sleep(1)
        await ctx.send(view=card("Announcement Sent", lines_of([("Sent", ok), ("Failed", fail)])))

    @dev.command(name="perms", aliases=["botperms"])
    async def dev_perms(self, ctx, guild_id: int = None):
        if g := await self.guild_or_error(ctx, guild_id):
            names = ("administrator", "manage_guild", "moderate_members", "ban_members", "kick_members",
                     "manage_roles", "manage_channels", "manage_messages", "manage_webhooks", "view_audit_log",
                     "manage_nicknames", "manage_emojis_and_stickers")
            rows = [f"{E.TICK if getattr(g.me.guild_permissions, n) else E.CROSS} {n.replace('_', ' ').title()}" for n in names]
            rows.append(f"{E.ARROW} Top role position: `{g.me.top_role.position}`")
            await ctx.send(view=card("Permissions", "\n".join(rows)))

    # ---------- users & developers ----------
    @dev.command(name="userinfo")
    async def dev_userinfo(self, ctx, user_id: int):
        u = await self.bot.fetch_user(user_id)
        await ctx.send(view=card(discord.utils.escape_markdown(str(u)), lines_of([
            ("ID", u.id), ("Bot", u.bot), ("Blacklisted", "yes" if u.id in self.users else "no"),
            ("Created", u.created_at.date())])))

    @dev.command(name="dm")
    async def dev_dm(self, ctx, user_id: int, *, message: str):
        try:
            await (await self.bot.fetch_user(user_id)).send(view=card(f"Message from {self.bot.user.name}", message))
            await ctx.send(view=success("DM sent."))
        except discord.HTTPException as ex:
            await ctx.send(view=error(f"Failed: {ex.text}"))

    @dev.group(name="developers", aliases=["devs"], invoke_without_command=True, case_insensitive=True)
    async def dev_developers(self, ctx):
        await self.paged(ctx, "Developers", [
            f"{E.ARROW} <@{u}> (`{u}`)" + (" — **primary**" if u == self.primary else "") for u in self.bot.owner_ids])

    @dev.command(name="adddev", aliases=["addowner"])
    async def dev_adddev(self, ctx, user: discord.User):
        if ctx.author.id != self.primary or user.bot:
            return await ctx.send(view=error("Only the primary developer can add a (non-bot) developer."))
        await db.execute("INSERT OR IGNORE INTO developers VALUES (?)", user.id)
        self.bot.owner_ids.add(user.id)
        await ctx.send(view=success(f"`{user.id}` is now a developer."))

    @dev.command(name="removedev", aliases=["rmdev", "removeowner"])
    async def dev_removedev(self, ctx, user: discord.User):
        if ctx.author.id != self.primary or user.id == self.primary:
            return await ctx.send(view=error("Only the primary developer can do this, and can't be removed."))
        if not await db.fetchone("SELECT 1 FROM developers WHERE user_id=?", user.id):
            return await ctx.send(view=error("Not an added developer (OWNER_IDS are edited in .env)."))
        await db.execute("DELETE FROM developers WHERE user_id=?", user.id)
        self.bot.owner_ids.discard(user.id)
        await ctx.send(view=success("Developer removed."))

    # ---------- blacklist ----------
    @dev.group(name="blacklist", aliases=["bl"], invoke_without_command=True, case_insensitive=True)
    async def dev_blacklist(self, ctx, user_id: int):
        if user_id in self.bot.owner_ids or user_id == self.bot.user.id:
            return await ctx.send(view=error("Can't blacklist a developer or the bot."))
        await db.execute("INSERT OR IGNORE INTO bl_users VALUES (?)", user_id)
        self.users.add(user_id)
        await ctx.send(view=success(f"`{user_id}` blacklisted: no commands, can't add the bot."))

    @dev_blacklist.command(name="list", aliases=["all"])
    async def dev_bl_list(self, ctx):
        await self.paged(ctx, "Blacklisted Users", [f"{E.ARROW} `{u}` — <@{u}>" for u in self.users])

    @dev.command(name="unblacklist", aliases=["unbl"])
    async def dev_unblacklist(self, ctx, user_id: int):
        await db.execute("DELETE FROM bl_users WHERE user_id=?", user_id)
        self.users.discard(user_id)
        await ctx.send(view=success(f"`{user_id}` removed from the blacklist."))

    @dev.group(name="blacklistserver", aliases=["blserver", "bls"], invoke_without_command=True, case_insensitive=True)
    async def dev_bls(self, ctx, guild_id: int):
        g = self.bot.get_guild(guild_id)
        await db.execute("INSERT OR REPLACE INTO bl_guilds VALUES (?, ?)", guild_id, g.name if g else None)
        self.guilds.add(guild_id)
        await ctx.send(view=success(f"Server `{guild_id}` blacklisted."))
        if g:
            await g.leave()

    @dev_bls.command(name="list", aliases=["all"])
    async def dev_bls_list(self, ctx):
        rows = await db.fetchall("SELECT guild_id, name FROM bl_guilds")
        await self.paged(ctx, "Blacklisted Servers", [f"{E.ARROW} `{g}` — {n or 'Unknown'}" for g, n in rows])

    @dev.command(name="unblacklistserver", aliases=["unblserver", "unbls"])
    async def dev_unbls(self, ctx, guild_id: int):
        await db.execute("DELETE FROM bl_guilds WHERE guild_id=?", guild_id)
        self.guilds.discard(guild_id)
        await ctx.send(view=success(f"Server `{guild_id}` removed from the blacklist."))

    # ---------- security ----------
    @dev.group(name="antinuke", aliases=["an"], invoke_without_command=True, case_insensitive=True)
    async def dev_antinuke(self, ctx):
        await ctx.send(view=card("Antinuke", "`dev antinuke list` · `dev antinuke tables`"))

    @dev_antinuke.command(name="list", aliases=["servers", "guilds"])
    async def dev_an_list(self, ctx):
        rows = await db.fetchall("SELECT guild_id FROM antinuke WHERE enabled=1")
        await self.paged(ctx, "Antinuke Servers", [
            self.guild_line(g) if (g := self.bot.get_guild(i)) else f"{E.ARROW} `{i}` — *not in server*" for (i,) in rows])

    @dev_antinuke.command(name="tables")
    async def dev_an_tables(self, ctx):
        rows = await db.fetchall("SELECT sql FROM sqlite_master WHERE name IN ('antinuke','whitelist','extraowners')")
        await self.output(ctx, "Antinuke tables", "\n\n".join(r[0] for r in rows), "sql")

    @dev.group(name="automod", aliases=["am"], invoke_without_command=True, case_insensitive=True)
    async def dev_automod(self, ctx):
        await ctx.send(view=card("Automod", "`dev automod rules` · `dev automod badge`"))

    @dev_automod.command(name="rules", aliases=["rule"])
    async def dev_am_rules(self, ctx):
        from cogs.automod import MODULES
        rows = await db.fetchall("SELECT modules FROM automod WHERE enabled=1")
        used = collections.Counter(m for (j,) in rows for m in json.loads(j))
        await ctx.send(view=card("Automod Rules", f"Servers with automod ON: `{len(rows)}`\n" + "\n".join(
            f"{E.ARROW} {name} · `{used[k]}`" for k, (name, _) in MODULES.items())))

    @dev_automod.command(name="badge", aliases=["count", "live", "check"])
    async def dev_am_badge(self, ctx):
        total = skipped = 0
        async with ctx.typing():
            for g in self.bot.guilds:
                try:
                    total += sum(r.creator_id == self.bot.user.id for r in await g.fetch_automod_rules())
                except discord.HTTPException:
                    skipped += 1
        await ctx.send(view=card("AutoMod Badge", lines_of([
            ("Native rules owned", f"{total}/100"), ("Servers not readable", skipped)])))

    # ---------- emojis ----------
    async def upload(self, ctx, items):
        """items: (name, async reader)"""
        status = await ctx.send(view=card("Emoji Upload", f"{E.LOADING} Uploading `{len(items)}`..."))
        have = {e.name for e in await self.bot.fetch_application_emojis()}
        done, skipped, bad = 0, 0, []
        for name, read in items:
            if name in have:
                skipped += 1
                continue
            try:
                await self.bot.create_application_emoji(name=name, image=await read())
                have.add(name)
                done += 1
            except (discord.HTTPException, ValueError, aiohttp.ClientError) as ex:
                bad.append(f"{name}: {ex}"[:120])
            await asyncio.sleep(0.7)
        await status.edit(view=card("Upload Complete", lines_of(
            [("Added", done), ("Skipped", skipped), ("Failed", len(bad))]) + "\n" + "\n".join(bad[:8])))

    @dev.command(name="get")
    async def dev_get(self, ctx, *, targets: str):
        found = {int(m[3]): (m[2], bool(m[1])) for m in TAG.finditer(targets)}
        for m in ID.finditer(TAG.sub(" ", targets)):
            e = self.bot.get_emoji(int(m[0]))
            found.setdefault(int(m[0]), (e.name, e.animated) if e else (f"emoji_{m[0]}", False))
        if not 0 < len(found) <= 20:
            return await ctx.send(view=error("Give 1 to 20 custom emojis or IDs."))
        async with aiohttp.ClientSession() as session:
            def reader(eid, animated):
                async def read():
                    url = f"https://cdn.discordapp.com/emojis/{eid}.{'gif' if animated else 'png'}?size=128"
                    async with session.get(url) as r:
                        if r.status != 200:
                            raise ValueError("not found on CDN")
                        return await r.read()
                return read
            await self.upload(ctx, [(n, reader(i, a)) for i, (n, a) in found.items()])

    @dev.command(name="getall")
    async def dev_getall(self, ctx, guild_id: int = None):
        if g := await self.guild_or_error(ctx, guild_id):
            await self.upload(ctx, [(e.name, e.read) for e in g.emojis])

    @dev.group(name="emojis", aliases=["emojicheck"], invoke_without_command=True, case_insensitive=True)
    async def dev_emojis(self, ctx):
        live = {str(e) for e in await self.bot.fetch_application_emojis()}
        try:
            saved = json.loads((DATA / "emojis.json").read_text())
        except (OSError, ValueError):
            saved = {}
        stale = [k for k, v in saved.items() if v not in live]
        missing = [s for s in E.all_slots() if s not in saved]
        await ctx.send(view=card("Emoji Health", lines_of([
            ("Slots", len(E.all_slots())), ("Set", len(saved)), ("On Discord", len(live))])
            + f"\n**Stale:** {', '.join(stale[:15]) or 'none'}\n**Fallback:** {', '.join(missing[:20]) or 'none'}\n"
            + " ".join(v for v in saved.values() if v in live)[:2000]))

    @dev_emojis.command(name="reload")
    async def dev_emojis_reload(self, ctx):
        await ctx.send(view=success(f"Reloaded `{E.reload()}` emojis."))

    # ---------- misc ----------
    @dev.command(name="logs", aliases=["log", "tail"])
    async def dev_logs(self, ctx, lines: int = 30):
        path = Path("logs/bot.log")
        if not path.exists():
            return await ctx.send(view=error("No log file yet."))
        with open(path, encoding="utf-8", errors="replace") as f:
            text = "".join(collections.deque(f, max(1, min(lines, 200))))
        await self.output(ctx, path.name, text, "log")

    @dev.command(name="backup")
    @commands.max_concurrency(1)
    async def dev_backup(self, ctx):
        buf, n = await asyncio.to_thread(backup_zip)
        try:
            await ctx.author.send(file=discord.File(buf, filename=f"backup-{int(time.time())}.zip"))
        except discord.HTTPException:
            return await ctx.send(view=error("Couldn't DM you (DMs closed or file too big)."))
        await ctx.send(view=success(f"Sent `{n}` database(s) to your DMs."))

    @dev.command(name="clearcache")
    async def dev_clearcache(self, ctx):
        self.bot._connection._messages.clear()
        await ctx.send(view=success("Message cache cleared."))

    @dev.command(name="tasks")
    async def dev_tasks(self, ctx):
        self.tasks = list(asyncio.all_tasks())
        await self.paged(ctx, "Tasks", [f"`{n}` {t.get_name()} · {t.get_coro().__qualname__}" for n, t in enumerate(self.tasks, 1)])

    @dev.command(name="cancel")
    async def dev_cancel(self, ctx, task_id: int):
        if not 0 < task_id <= len(self.tasks):
            return await ctx.send(view=error("Run `dev tasks` first, then use its number."))
        self.tasks[task_id - 1].cancel()
        await ctx.send(view=success("Task cancelled."))

    @dev.command(name="source")
    async def dev_source(self, ctx, *, name: str):
        cmd = self.bot.get_command(name)
        if not cmd:
            return await ctx.send(view=error("Command not found."))
        await self.output(ctx, f"Source: {cmd.qualified_name}", inspect.getsource(cmd.callback))

    @dev.command(name="sudo")
    async def dev_sudo(self, ctx, member: discord.Member, *, cmd: str):
        msg = copy.copy(ctx.message)
        msg.author, msg.content = member, ctx.prefix + cmd
        await self.bot.invoke(await self.bot.get_context(msg))


async def setup(bot):
    await bot.add_cog(DevPanel(bot))
