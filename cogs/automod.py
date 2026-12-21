import re
import json
import time
import datetime
from collections import defaultdict, deque
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, status_view
from utils.components import finish, button, row, panel, header, Owned, TextModal, confirm_view
from utils.badwords import DEFAULT_WORDS

MODULES = {
    "spam": ("Anti Spam", "Burst spam (10/5 s) + repeat content (5x in 15 s)"),
    "link": ("Anti Link", "Block external links and invites"),
    "nsfw": ("Anti NSFW", "Block NSFW links and domains"),
    "caps": ("Anti Caps", "Block messages that are mostly capital letters"),
    "emoji": ("Anti Emoji Spam", "Block messages with too many emojis"),
    "attach": ("Anti Attachment Spam", "Block attachment floods (5 in 10 s)"),
    "chars": ("Anti Char Limit", "Block very long messages (1500+ chars)"),
    "newline": ("Anti Newline Spam", "Block messages with too many new lines"),
    "scam": ("Anti Scam Spread", "Block fake nitro / steam scam links"),
    "badwords": ("Anti Bad Words", "Block messages with bad words"),
}
PUNISHMENTS = {
    "delete": "Delete message only", "warn": "Delete + warn", "mute": "Delete + mute (10 minutes)",
    "kick": "Delete + kick", "ban": "Delete + ban",
}
LINK_RE = re.compile(r"(https?://\S+|discord(?:\.gg|(?:app)?\.com/invite)/\S+)", re.I)
NSFW_DOMAINS = ("pornhub", "xvideos", "xnxx", "xhamster", "onlyfans", "redtube", "youporn", "rule34", "nhentai", "hentai", "brazzers", "chaturbate")
SCAM_RE = re.compile(r"(free\s*nitro|nitro\s*(gift|free)|steam\s*(gift|community)\S*\s*(free|gift)|"
                     r"d[il1]sc[o0]rd-?(gift|nitro|app)\.(?!com\b)\w+|dlscord|disc0rd|discrod|discordgift\.|steamcommunlty|steancommunity)", re.I)
EMOJI_RE = re.compile(r"<a?:\w+:\d+>|[\U0001F300-\U0001FAFF\u2600-\u27BF]")
NOT_CONFIGURED = "### Not Configured\nRun `automod setup` to configure automod."


async def get_cfg(gid):
    r = await db.fetchone("SELECT enabled, modules, punishment, words FROM automod WHERE guild_id=?", gid)
    if not r:
        return None
    return {"enabled": bool(r[0]), "modules": json.loads(r[1]), "punishment": r[2], "words": json.loads(r[3]) if r[3] else None}


# ---------------------------------------------------------------- setup session
from utils.banners import banner


class AutomodSetup(Owned):
    def __init__(self, ctx, existing):
        super().__init__(ctx)
        ex = existing or {}
        self.modules = ex.get("modules", [])
        self.punishment = ex.get("punishment", "timeout:2")
        self.words = ex.get("words")  # None = default list
        self.word_choice = "custom" if self.words else "default"

    def start(self):
        sel = ui.Select(placeholder="Select modules to enable...", min_values=0, max_values=len(MODULES), options=[
            discord.SelectOption(label=n, description=d, value=k, default=k in self.modules) for k, (n, d) in MODULES.items()])

        async def pick(i):
            self.modules = list(sel.values)
            await i.response.edit_message(view=self.start())
        sel.callback = self.guard(pick)

        async def configure(i):
            if not self.modules:
                return await i.response.send_message("Select at least one module first.", ephemeral=True)

            async def done(mi, vals):
                kind = vals[0].strip().lower()
                if kind not in ("timeout", "kick", "ban"):
                    return await mi.response.send_message("Punishment must be `timeout`, `kick` or `ban`.", ephemeral=True)
                mins = int(vals[1]) if vals[1].strip().isdigit() else 2
                self.punishment = f"timeout:{max(1, min(mins, 40320))}" if kind == "timeout" else kind
                if "badwords" in self.modules:
                    return await mi.response.edit_message(view=self.words_page())
                await self.save(mi)
            cur = self.punishment.split(":")[0]
            await i.response.send_modal(TextModal("Configure Automod", [
                ("Punishment", cur, False, True, "timeout, kick or ban"),
                ("Timeout duration (minutes)", self.punishment.split(":")[1] if ":" in self.punishment else "2", False, False)], done))

        async def confirm(i):
            # Configure dabaye bina: jo punishment abhi hai (default timeout 2 min) usi se save
            if not self.modules:
                return await i.response.send_message("Select at least one module first.", ephemeral=True)
            if "badwords" in self.modules:
                return await i.response.edit_message(view=self.words_page())
            await self.save(i)

        enabled = "\n".join(f"{E.TICK} {MODULES[m][0]}" for m in self.modules)
        return panel(
            banner("automod"),
            ui.TextDisplay("> Select modules to enable, then hit\n> **Configure** to set punishment."),
            sep(), (ui.TextDisplay(enabled) if enabled else None), (sep() if enabled else None), row(sel), sep(),
            row(button("Configure", self.guard(configure)),
                button("Confirm", self.guard(confirm), discord.ButtonStyle.success, disabled=not self.modules)),
        )

    def words_page(self):
        sel = ui.Select(placeholder="Choose a word list...", options=[
            discord.SelectOption(label=f"Default list — {len(DEFAULT_WORDS)} words", value="default", default=self.word_choice == "default"),
            discord.SelectOption(label="Custom list — enter my own words", value="custom", default=self.word_choice == "custom"),
        ])

        async def pick(i):
            if sel.values[0] == "default":
                self.word_choice, self.words = "default", None
                return await i.response.edit_message(view=self.words_page())

            async def done(mi, vals):
                words = [w.strip().lower() for w in re.split(r"[,\n]", vals[0]) if w.strip()]
                self.word_choice, self.words = ("custom", words) if words else ("default", None)
                await mi.response.edit_message(view=self.words_page())
            await i.response.send_modal(TextModal("Custom Word List", [("Words (comma separated)", ", ".join(self.words or []), True, True)], done))
        sel.callback = self.guard(pick)

        async def view_list(i):
            words = self.words or DEFAULT_WORDS
            await i.response.send_message(view=panel(ui.TextDisplay(
                f"### Word List — {'Custom' if self.words else 'Default'} list — {len(words)} words\n" + ", ".join(words[:120])[:3800])), ephemeral=True)

        async def back_cb(i):
            await i.response.edit_message(view=self.start())

        current = f"Custom list ({len(self.words)} words)" if self.words else f"Default list ({len(DEFAULT_WORDS)} words)"
        return panel(
            ui.TextDisplay(f"**Anti Bad Words — Word List**\n{self.ctx.bot.user.name}'s built-in list covers **{len(DEFAULT_WORDS)} words** across English, Hindi and more.\n\n"
                           f"Currently saved: **{current}** —\npick a list below to change"),
            sep(), row(sel),
            row(button("View Word List", self.guard(view_list)),
                button("Save & Finish", self.guard(self.save), discord.ButtonStyle.success), button("Back", self.guard(back_cb))),
        )

    async def save(self, i):
        await db.execute("INSERT OR REPLACE INTO automod (guild_id, enabled, modules, punishment, words) VALUES (?, 1, ?, ?, ?)",
                         i.guild_id, json.dumps(self.modules), self.punishment, json.dumps(self.words) if self.words else None)
        cog = self.ctx.bot.get_cog("Automod")
        if cog:
            cog.cache.pop(i.guild_id, None)
        await i.response.edit_message(view=status_view(f"{E.TICK} Automod Enabled", "Your automod modules are now active and\nwill protect your server.\n"
                                                    "-# Run **automod disable** to pause or **automod reset** to clear all settings."))

    async def cancel(self, i):
        await finish(i, "Setup cancelled.")


# ---------------------------------------------------------------- cog
class Automod(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.msgs = defaultdict(lambda: deque(maxlen=20))     # (g,u) -> timestamps
        self.contents = defaultdict(lambda: deque(maxlen=10))  # (g,u) -> (ts, content)
        self.attach = defaultdict(lambda: deque(maxlen=10))
        self.cache = {}  # guild_id -> cfg (DB hits kam karne ke liye)

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS automod (guild_id INTEGER PRIMARY KEY, enabled INTEGER, modules TEXT, punishment TEXT, words TEXT);
        CREATE TABLE IF NOT EXISTS automod_wl (guild_id INTEGER, target_id INTEGER, kind TEXT, PRIMARY KEY (guild_id, target_id));
        """)
        await db.conn.commit()

    async def cfg(self, gid, fresh=False):
        if fresh or gid not in self.cache:
            self.cache[gid] = await get_cfg(gid)
        return self.cache[gid]

    # ---------------- commands
    @commands.group(name="automod", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def automod(self, ctx):
        """Automatically moderate spam, links, bad words and more."""
        await ctx.invoke(self.bot.get_command("help"), command="automod")

    @automod.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def am_setup(self, ctx):
        """Pick automod modules, punishment and word list."""
        s = AutomodSetup(ctx, await self.cfg(ctx.guild.id, fresh=True))
        await ctx.send(view=s.start())

    @automod.command(name="config", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def am_config(self, ctx):
        """Show the configured automod modules and optional filters."""
        cfg = await self.cfg(ctx.guild.id, fresh=True)
        source = self.bot.get_cog("SourceFilter")
        filters = source.configs.get(ctx.guild.id) if source else None
        filter_names = ("links", "invites", "caps", "spam", "mentions", "emojispam", "nsfwlinks")
        active = [name for name in filter_names if filters and filters.get(name)]
        if filters and filters.get("words"):
            active.append("words")
        if not cfg and not active:
            mention = ctx.author.mention
            return await ctx.send(view=panel(ui.TextDisplay(f"{E.UI_WARNING} {mention} · No filters are currently configured."), timeout=None),
                                  allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[ctx.author]))
        lines = []
        if cfg:
            names = [MODULES.get(key, (key,))[0] for key in cfg['modules']]
            lines.extend((f"**AutoMod:** {'On' if cfg['enabled'] else 'Off'}",
                          f"**Modules:** {', '.join(names) or 'None'}",
                          f"**Punishment:** {cfg['punishment']}"))
        if filters and (active or filters.get('enabled')):
            lines.extend((f"**Additional filters:** {'On' if filters.get('enabled') else 'Off'}",
                          f"**Filters:** {', '.join(active) or 'None'}"))
        await ctx.send(view=panel(ui.TextDisplay('### AutoMod Configuration\n' + '\n'.join(lines)), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @automod.command(name="enable", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def am_enable(self, ctx):
        """Enable automod."""
        c = await self.cfg(ctx.guild.id, fresh=True)
        if not c:
            return await ctx.send(view=panel(ui.TextDisplay("### Not Configured\nRun `automod setup` before enabling automod."), timeout=None))
        if c["enabled"]:
            return await ctx.send(view=panel(ui.TextDisplay(f"**{E.CROSS} Already Enabled**\nAutomod is already active for this server."), timeout=None))
        await db.execute("UPDATE automod SET enabled=1 WHERE guild_id=?", ctx.guild.id)
        self.cache.pop(ctx.guild.id, None)
        await ctx.send(view=status_view(f"{E.TICK} Automod Enabled", "Protection modules are now active.\nRun **automod disable** to pause automod."))

    @automod.command(name="disable", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def am_disable(self, ctx):
        """Disable automod."""
        c = await self.cfg(ctx.guild.id, fresh=True)
        if not c:
            return await ctx.send(view=panel(ui.TextDisplay(NOT_CONFIGURED), timeout=None))

        async def yes(i):
            await db.execute("UPDATE automod SET enabled=0 WHERE guild_id=?", i.guild_id)
            self.cache.pop(i.guild_id, None)
            await i.response.edit_message(view=panel(header(ctx.guild, "> Automod has been disabled."), ui.TextDisplay("You can use `automod setup` to set it up again.")))
        await ctx.send(view=confirm_view(ctx, "Do you really want to proceed with the disable?", "Confirm Disable", yes))

    @automod.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def am_reset(self, ctx):
        """Reset all automod settings."""
        if not await self.cfg(ctx.guild.id, fresh=True):
            return await ctx.send(view=panel(ui.TextDisplay(NOT_CONFIGURED), timeout=None))

        async def yes(i):
            await db.execute("DELETE FROM automod WHERE guild_id=?", i.guild_id)
            await db.execute("DELETE FROM automod_wl WHERE guild_id=?", i.guild_id)
            self.cache.pop(i.guild_id, None)
            await finish(i, "Automod configuration has been reset.", ctx.guild)
        await ctx.send(view=confirm_view(ctx, "Do you really want to proceed with the reset?", "Confirm Reset", yes))

    @automod.command(name="whitelist", extras={"perm": "Manage Server", "usage": "automod whitelist [@user|@role|#channel]"})
    @commands.has_permissions(manage_guild=True)
    async def am_whitelist(self, ctx, target: discord.Member | discord.Role | discord.TextChannel = None):
        """Toggle a user, role or channel to be ignored by automod. No argument shows the list."""
        if target is None:
            rows = await db.fetchall("SELECT target_id, kind FROM automod_wl WHERE guild_id=?", ctx.guild.id)
            fmt = {"user": "<@{}>", "role": "<@&{}>", "channel": "<#{}>"}
            body = "\n".join(f"`{i}.` " + fmt[k].format(t) for i, (t, k) in enumerate(rows, 1)) or "Nothing is whitelisted."
            return await ctx.send(view=panel(ui.TextDisplay(f"### Automod Whitelist\n{body}"), timeout=None))
        kind = "user" if isinstance(target, discord.Member) else "role" if isinstance(target, discord.Role) else "channel"
        exists = await db.fetchone("SELECT 1 FROM automod_wl WHERE guild_id=? AND target_id=?", ctx.guild.id, target.id)
        if exists:
            await db.execute("DELETE FROM automod_wl WHERE guild_id=? AND target_id=?", ctx.guild.id, target.id)
            text = f"{target.mention} removed from the automod whitelist."
        else:
            await db.execute("INSERT INTO automod_wl VALUES (?, ?, ?)", ctx.guild.id, target.id, kind)
            text = f"{target.mention} added to the automod whitelist."
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · {text}"), timeout=None))

    # ---------------- engine
    def check(self, m: discord.Message, modules, words):
        key, now, text = (m.guild.id, m.author.id), time.time(), m.content
        low = text.lower()
        if "spam" in modules:
            self.msgs[key].append(now)
            if sum(1 for t in self.msgs[key] if now - t <= 5) >= 10:
                return "Spam"
            if text:
                self.contents[key].append((now, low))
                if sum(1 for t, c in self.contents[key] if c == low and now - t <= 15) >= 5:
                    return "Repeated messages"
        if "scam" in modules and SCAM_RE.search(text):
            return "Scam link"
        if "nsfw" in modules and LINK_RE.search(text) and any(d in low for d in NSFW_DOMAINS):
            return "NSFW link"
        if "link" in modules and LINK_RE.search(text):
            return "Links are not allowed"
        if "badwords" in modules:
            for w in words or DEFAULT_WORDS:
                if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", low):
                    return "Bad words"
        letters = [c for c in text if c.isalpha()]
        if "caps" in modules and len(letters) >= 10 and sum(c.isupper() for c in letters) / len(letters) > 0.7:
            return "Too many capital letters"
        if "emoji" in modules and len(EMOJI_RE.findall(text)) > 8:
            return "Emoji spam"
        if "chars" in modules and len(text) > 1500:
            return "Message too long"
        if "newline" in modules and text.count("\n") > 15:
            return "Newline spam"
        if "attach" in modules and m.attachments:
            for _ in m.attachments:
                self.attach[key].append(now)
            if sum(1 for t in self.attach[key] if now - t <= 10) >= 5:
                return "Attachment spam"
        return None

    async def whitelisted(self, m: discord.Message):
        ids = {m.author.id, m.channel.id, *(r.id for r in m.author.roles)}
        if getattr(m.channel, "category_id", None):
            ids.add(m.channel.category_id)
        q = f"SELECT 1 FROM automod_wl WHERE guild_id=? AND target_id IN ({','.join('?' * len(ids))}) LIMIT 1"
        return bool(await db.fetchone(q, m.guild.id, *ids))

    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot or not isinstance(m.author, discord.Member):
            return
        security = self.bot.get_cog('SecurityExtras')
        if security and await security.scan(m):
            return
        if await self.scan_existing(m):
            return
        whitelisted = None
        blacklist = self.bot.get_cog('WordBlacklist')
        if blacklist and blacklist.words.get(m.guild.id):
            whitelisted = await self.whitelisted(m)
            if not whitelisted and await blacklist.scan(m):
                return
        source_filter = self.bot.get_cog('SourceFilter')
        if source_filter and source_filter.configs.get(m.guild.id, {}).get('enabled'):
            if whitelisted is None:
                whitelisted = await self.whitelisted(m)
            if not whitelisted and await source_filter.scan(m):
                return
        channel_rules = self.bot.get_cog('ChannelRules')
        if channel_rules and await channel_rules.on_message(m):
            return
        source_locks = self.bot.get_cog('SourceLocks')
        if source_locks:
            await source_locks.on_message(m)
        keto = self.bot.get_cog('Keto')
        if keto and await keto.on_message(m):
            return
        highlights = self.bot.get_cog('Highlights')
        if highlights:
            await highlights.on_message(m)

    async def scan_existing(self, m: discord.Message):
        c = await self.cfg(m.guild.id)
        if not c or not c["enabled"]:
            return
        if m.author.guild_permissions.manage_guild or m.author.id == m.guild.owner_id:
            return
        reason = self.check(m, c["modules"], c["words"])
        if not reason or await self.whitelisted(m):
            return
        try:
            await m.delete()
        except discord.HTTPException:
            pass
        p, full = c["punishment"], f"Automod | {reason}"
        try:
            if p.startswith("timeout"):
                mins = int(p.split(":")[1]) if ":" in p else 2
                await m.author.timeout(datetime.timedelta(minutes=mins), reason=full)
            elif p == "kick":
                await m.author.kick(reason=full)
            elif p == "ban":
                await m.author.ban(reason=full, delete_message_days=1)
        except discord.HTTPException:
            pass
        try:
            await m.channel.send(view=panel(ui.TextDisplay(f"{E.WARN} · {m.author.mention}, {reason.lower()}."), timeout=None),
                                 delete_after=5)
        except discord.HTTPException:
            pass
        return True


async def setup(bot):
    await bot.add_cog(Automod(bot))
