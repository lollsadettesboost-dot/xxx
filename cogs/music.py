import os
import asyncio
import colorsys
import io
import re
import aiohttp
import discord
import wavelink
from PIL import Image, ImageDraw
from discord import ui
from discord.ext import commands
from cogs.help import show_usage
from utils import db, timeparse
from utils.music_presets import MUSIC_EQ
from utils import emojis as E
from utils.ui import sep, error, success, neutral_box, ACCENT, WHITE
from utils.components import panel, TextModal

LAVALINK_URI = os.getenv("LAVALINK_URI", "http://localhost:2333")
LAVALINK_PASSWORD = os.getenv("LAVALINK_PASSWORD", "youshallnotpass")
STAY_RETURN_DELAY = 1.5
STYLES = ["container", "embed", "minimal"]
MUSIC_SOURCES = {"yt": "ytsearch", "youtube": "ytsearch", "sp": "spsearch", "spotify": "spsearch",
                 "sc": "scsearch", "soundcloud": "scsearch", "am": "amsearch", "apple": "amsearch",
                 "dz": "dzsearch", "deezer": "dzsearch", "js": "jssearch", "jiosaavn": "jssearch"}


def parse_music_query(text):
    words, source, position = [], None, None
    parts = text.split()
    index = 0
    while index < len(parts):
        part = parts[index]
        if part in ("--src", "--source", "--pos", "--position") and index + 1 < len(parts):
            index += 1
            value = parts[index]
            if part in ("--src", "--source"):
                source = MUSIC_SOURCES.get(value.lower())
            elif value.isdigit() and int(value) > 0:
                position = int(value)
        else:
            words.append(part)
        index += 1
    return " ".join(words), source, position


def dur(ms):
    if ms is None:
        return "LIVE"
    s = int(ms // 1000)
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def bar(pos, length, size=14):
    if not length:
        return "🔴 LIVE"
    n = int(size * min(pos / length, 1))
    return "▬" * n + "🔘" + "▬" * (size - n)


def human_dur(ms):
    """3m 5s / 1h 2m 3s (player card ke liye)."""
    if ms is None:
        return "LIVE"
    s = int(ms // 1000)
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return " ".join(x for x in (f"{h}h" if h else "", f"{m}m" if (m or h) else "", f"{s}s") if x)


def ordinal(n):
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def clean_title(title):
    """'Aarzu (with Asim Azhar)' -> 'Aarzu' (player card ka title)."""
    return re.sub(r"\s*[\(\[](?:with|feat\.?|ft\.?)\b[^\)\]]*[\)\]]\s*$", "", title, flags=re.I).strip() or title


def bar_image(pos, length, w=900, h=64):
    """Rounded progress bar (blue filled + white), player card ke neeche."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = h // 4
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=(255, 255, 255, 255))
    frac = 0.0 if not length else max(0.0, min(pos / length, 1.0))
    fw = w - 1 if not length else max(int(w * frac), h)
    d.rounded_rectangle((0, 0, fw, h - 1), radius=r, fill=(99, 148, 232, 255))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def _pick_color(data):
    """Image bytes -> sabse dominant *rang-birangi* colour (grey/black/white ko chhod ke)."""
    im = Image.open(io.BytesIO(data)).convert("RGB").resize((96, 96))
    q = im.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()
    best, best_score = None, -1.0
    for count, idx in q.getcolors():
        r_, g_, b_ = pal[idx * 3: idx * 3 + 3]
        h, sat, v = colorsys.rgb_to_hsv(r_ / 255, g_ / 255, b_ / 255)
        if v < 0.18 or (v > 0.96 and sat < 0.1):  # almost black / pure white skip
            continue
        score = count * (0.25 + sat)
        if score > best_score:
            best, best_score = (r_, g_, b_), score
    if best is None:  # poora image dull hai -> sabse bada colour hi le lo
        idx = max(q.getcolors())[1]
        best = tuple(pal[idx * 3: idx * 3 + 3])
    return (best[0] << 16) | (best[1] << 8) | best[2]


async def artwork_color(url):
    """Thumbnail ka dominant colour -> card ki side patti (original jaisa)."""
    if not url:
        return ACCENT
    urls = [url]
    if "maxresdefault" in url:  # YouTube pe maxres aksar 404 hota hai
        urls.append(url.replace("maxresdefault", "hqdefault"))
    for u in urls:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6), headers={"User-Agent": "Mozilla/5.0"}) as sess:
                async with sess.get(u) as r:
                    if r.status != 200:
                        continue
                    data = await r.read()
            return await asyncio.get_running_loop().run_in_executor(None, _pick_color, data)
        except Exception:
            continue
    return ACCENT


def tline(t, n=None):
    return f"{f'`{n}.` ' if n else ''}[{t.title[:60]}]({t.uri}) — {t.author[:30]} `{dur(t.length)}`"


def controls(paused=False):
    """Icon-only row (original jaisa): prev, pause, next, replay, •••"""
    r = ui.ActionRow()
    # Replay/More: custom emoji ho to icon-only, nahi to text label (unicode ellipsis Discord reject kar deta hai)
    custom = E.is_custom(E.RESTART) and E.is_custom(E.MORE)
    if paused:  # original: paused hone par  prev, play, next, X
        buttons = ((None, E.PREV, "mu:prev"), (None, E.PLAY, "mu:pause"), (None, E.NEXT, "mu:skip"), (None, E.STOP, "mu:stop"))
    else:
        buttons = (
            (None, E.PREV, "mu:prev"),
            (None, E.PAUSE, "mu:pause"),
            (None, E.NEXT, "mu:skip"),
            (None if custom else "Replay", E.RESTART if custom else None, "mu:restart"),
            (None if custom else "More", E.MORE if custom else None, "mu:more"),
        )
    for label, emoji, cid in buttons:
        r.add_item(ui.Button(label=label, emoji=emoji, custom_id=cid, style=discord.ButtonStyle.secondary))
    return r


def _icon_row(*items):
    r = ui.ActionRow()
    for emoji, cid in items:
        r.add_item(ui.Button(emoji=emoji, custom_id=cid, style=discord.ButtonStyle.secondary))
    return r


def more_view(p):
    """••• dabane pe: ephemeral icon panel (Playback / Music / Controls / Library) — original jaisa."""
    t = p.current
    if t:
        head = f"{clean_title(t.title)} — {t.author}"
        head = (head[:31].rstrip() + "...") if len(head) > 34 else head
        head += f" ({dur(p.position)} / {dur(t.length)})"
    else:
        head = "Nothing is playing"
    v = ui.LayoutView(timeout=300)
    v.add_item(ui.Container(
        ui.TextDisplay(head),
        ui.TextDisplay("Playback"),
        _icon_row((E.PREV, "mu:prev"), (E.PLAY if p.paused else E.PAUSE, "mu:pause"), (E.NEXT, "mu:skip"), (E.STOP, "mu:stop")),
        ui.TextDisplay("Music"),
        _icon_row((E.QUEUE, "mu:queue"), (E.LYRICS, "mu:lyrics"), (E.ADD, "mu:add"), (E.SEARCH, "mu:search"), (E.SIMILAR, "mu:similar")),
        ui.TextDisplay("Controls"),
        _icon_row((E.LIKE, "mu:like"), (E.VOLUME, "mu:volume"), (E.LOOP, "mu:loop"), (E.SHUFFLE, "mu:shuffle")),
        ui.TextDisplay("Library"),
        _icon_row((E.LIKED, "mu:liked"), (E.HISTORY, "mu:history")),
    ))
    return v


def plain(text, color=None):
    return ui.LayoutView(timeout=None).add_item(ui.Container(ui.TextDisplay(text), accent_colour=color))


class Music(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.settings = {}  # guild -> {"fair": bool, "style": str, "stay": bool, "text": channel_id}
        self._node = None
        self._node_session = None
        self._node_task = None
        self._stay_task = None
        self._last_voice_task = None
        self._last_voice_ready = False
        self._stay_returns = {}
        self._stay_locks = {}

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS music_settings (guild_id INTEGER PRIMARY KEY, style TEXT DEFAULT 'container', stay INTEGER DEFAULT 0,
            stay_channel INTEGER, fair INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS liked_songs (user_id INTEGER, uri TEXT, title TEXT, author TEXT, PRIMARY KEY (user_id, uri));
        CREATE TABLE IF NOT EXISTS voice_last_channels (guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL);
        """)
        await db.conn.commit()
        for g, style, stay, ch, fair in await db.fetchall("SELECT * FROM music_settings"):
            self.settings[g] = {"style": style, "stay": bool(stay), "stay_channel": ch, "fair": bool(fair)}
        self._node_task = asyncio.create_task(self.connect_node())
        self._stay_task = asyncio.create_task(self.restore_stay_channels())
        self._last_voice_task = asyncio.create_task(self.restore_last_channels())

    async def cog_unload(self):
        tasks = [task for task in (self._node_task, self._stay_task, self._last_voice_task, *self._stay_returns.values()) if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._node:
            await self._node.close(eject=wavelink.Pool.nodes.get(self._node.identifier) is self._node)
        if self._node_session:
            await self._node_session.close()

    async def connect_node(self):
        await self.bot.wait_until_ready()
        if not LAVALINK_URI.strip() or not LAVALINK_PASSWORD.strip():
            print("[music] Lavalink is not configured; no connection attempt will be made.")
            return
        try:
            self._node_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15, connect=10))
            self._node = wavelink.Node(identifier="main", uri=LAVALINK_URI, password=LAVALINK_PASSWORD,
                                       retries=0, session=self._node_session)
            await wavelink.Pool.connect(nodes=[self._node], client=self.bot, cache_capacity=100)
            if self._node.status is not wavelink.NodeStatus.DISCONNECTED:
                return
        except Exception as exc:
            print(f"[music] Lavalink connection failed ({type(exc).__name__}); restart after fixing the configuration.")
        else:
            print("[music] Lavalink connection failed; restart after fixing the configuration.")
        if self._node:
            await self._node.close(eject=wavelink.Pool.nodes.get(self._node.identifier) is self._node)
            self._node = None
        if self._node_session:
            await self._node_session.close()
            self._node_session = None

    def stay_lock(self, guild_id):
        return self._stay_locks.setdefault(guild_id, asyncio.Lock())

    @staticmethod
    def can_stay_in(guild, channel):
        if not channel or channel.type not in (discord.ChannelType.voice, discord.ChannelType.stage_voice) or not guild.me:
            return False
        permissions = channel.permissions_for(guild.me)
        return permissions.view_channel and permissions.connect

    def cancel_stay_return(self, guild_id):
        task = self._stay_returns.pop(guild_id, None)
        if task and task is not asyncio.current_task():
            task.cancel()

    def schedule_stay_return(self, guild):
        if guild.id in self._stay_returns:
            return

        async def restore():
            try:
                await asyncio.sleep(STAY_RETURN_DELAY)
                async with self.stay_lock(guild.id):
                    settings = self.st(guild.id)
                    channel = guild.get_channel(settings['stay_channel']) if settings['stay_channel'] else None
                    current = guild.me.voice.channel if guild.me and guild.me.voice else None
                    if settings['stay'] and self.can_stay_in(guild, channel) and current != channel:
                        await guild.change_voice_state(channel=channel, self_deaf=True)
            except (discord.HTTPException, discord.ClientException, OSError) as exc:
                print(f"[24/7] Voice connection failed ({type(exc).__name__}).")

        task = asyncio.create_task(restore())
        self._stay_returns[guild.id] = task
        task.add_done_callback(lambda finished: self._stay_returns.pop(guild.id, None)
                               if self._stay_returns.get(guild.id) is finished else None)

    async def restore_stay_channels(self):
        await self.bot.wait_until_ready()
        for guild_id, settings in self.settings.items():
            if settings['stay'] and settings['stay_channel'] and (guild := self.bot.get_guild(guild_id)):
                self.schedule_stay_return(guild)

    async def restore_last_channels(self):
        """Rejoin the previous non-24/7 channel once, without starting a player."""
        await self.bot.wait_until_ready()
        try:
            for guild_id, channel_id in await db.fetchall('SELECT guild_id,channel_id FROM voice_last_channels'):
                if self.st(guild_id)['stay'] or not (guild := self.bot.get_guild(guild_id)):
                    continue
                channel = guild.get_channel(channel_id)
                current = guild.me.voice.channel if guild.me and guild.me.voice else None
                if self.can_stay_in(guild, channel) and current != channel:
                    try:
                        await guild.change_voice_state(channel=channel, self_deaf=True)
                    except (discord.HTTPException, discord.ClientException, OSError) as exc:
                        print(f"[voice] Rejoin failed ({type(exc).__name__}).")
        finally:
            self._last_voice_ready = True

    @commands.Cog.listener()
    async def on_ready(self):
        await self.restore_stay_channels()

    def st(self, gid):
        return self.settings.setdefault(gid, {"style": "container", "stay": False, "stay_channel": None, "fair": False})

    async def save_st(self, gid):
        s = self.st(gid)
        await db.execute("INSERT OR REPLACE INTO music_settings VALUES (?, ?, ?, ?, ?)", gid, s["style"], int(s["stay"]), s["stay_channel"], int(s["fair"]))

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    # ---------------- helpers
    async def get_player(self, ctx, connect=True) -> wavelink.Player | None:
        player: wavelink.Player = ctx.voice_client
        if player:
            if not ctx.author.voice or ctx.author.voice.channel != player.channel:
                await ctx.send(view=error(f"You need to be in {player.channel.mention} to use this."))
                return None
            # A player restored/reused by the 24/7 reconnect flow may not have
            # a text channel assigned. Without `home`, track_start cannot post
            # the Now Playing card even though audio plays normally.
            if not getattr(player, "home", None):
                player.home = ctx.channel
            return player
        if not connect:
            await ctx.send(view=error("I'm not playing anything right now."))
            return None
        if not ctx.author.voice:
            await ctx.send(view=error("Join a voice channel first."))
            return None
        try:
            player = await ctx.author.voice.channel.connect(cls=wavelink.Player, self_deaf=True)
        except (wavelink.InvalidNodeException, wavelink.ChannelTimeoutException):
            await ctx.send(view=error("Music server is offline right now. Try again later."))
            return None
        except discord.ClientException:
            await ctx.send(view=error("I couldn't join your voice channel."))
            return None
        player.autoplay = wavelink.AutoPlayMode.partial
        player.home = ctx.channel
        if self.st(ctx.guild.id)["stay"]:
            player.inactive_timeout = None
        return player

    def fair_insert(self, player, track):
        """Fairplay: har user ke gaane baari baari se bajte hain."""
        req = lambda t: getattr(t.extras, "requester", None)
        me = req(track)
        mine = sum(1 for t in player.queue if req(t) == me)
        seen = {}
        for idx, t in enumerate(player.queue):
            r = req(t)
            seen[r] = seen.get(r, 0) + 1
            if r != me and seen[r] > mine + 1:
                return player.queue.put_at(idx, track)
        player.queue.put(track)

    async def add_to_queue(self, player, query, user, source=None, position=None):
        """Search + queue mein daalo. Returns (text, ok)."""
        try:
            results = await wavelink.Playable.search(query, source=source) if source else await wavelink.Playable.search(query)
        except Exception:
            results = None
        if not results:
            return "No results found.", False
        pos = len(player.queue)
        if isinstance(results, wavelink.Playlist):
            for t in results.tracks:
                t.extras = {"requester": user.id}
            if position is None:
                added = player.queue.put(results.tracks)
            else:
                index = min(position - 1, len(player.queue))
                for track in reversed(results.tracks):
                    player.queue.put_at(index, track)
                added = len(results.tracks)
            return f"{user.mention}: Added `{added}` tracks from `{results.name}` to the queue", True
        t = results[0]
        t.extras = {"requester": user.id}
        if position is not None:
            pos = min(position - 1, len(player.queue))
            player.queue.put_at(pos, t)
        elif self.st(player.guild.id)["fair"]:
            self.fair_insert(player, t)
            pos = list(player.queue).index(t) if t in list(player.queue) else pos
        else:
            player.queue.put(t)
        track_name = f"{t.title} - {t.author}"
        track_link = getattr(t, "uri", None)
        added_text = f"[{track_name}]({track_link})" if track_link else f"`{track_name}`"
        return f"{user.mention}: Added {added_text} to `{ordinal(pos)}` in the **queue**", True

    async def kick(self, player):
        if not player.playing and not player.queue.is_empty:
            await player.play(player.queue.get(), volume=getattr(player, "vol", 80))

    async def enqueue(self, ctx, player, query, source=None, position=None):
        # original jaisa: pehle "searching for ..." message, phir wahi edit hota hai
        shown = query[:60].replace("`", "")
        msg = await ctx.send(view=plain(f"{E.LOADING} searching for `{shown}`..."))
        text, ok = await self.add_to_queue(player, query, ctx.author, source, position)
        try:
            await msg.edit(view=plain(text) if ok else error(text), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
        if ok:
            await self.kick(player)

    async def refresh_card(self, p):
        """Player card ko abhi ki state (pause/bar) ke saath edit karo."""
        msg, t = getattr(p, "np_msg", None), p.current
        if not msg or not t or self.st(p.guild.id)["style"] == "embed":
            return
        v, f = self.np_view(p, t)
        try:
            await msg.edit(view=v, attachments=[f] if f else [])
        except discord.HTTPException:
            pass

    @staticmethod
    def same_track(a, b):
        """wavelink kabhi alag object deta hai - isliye identity nahi, track ki pehchaan se milao."""
        if a is None or b is None:
            return False
        return a is b or (getattr(a, "identifier", None) == getattr(b, "identifier", None) and a.title == b.title)

    PRIORITY_EMOJIS = ("bar_left_full", "bar_mid_full", "bar_mid_empty", "bar_right_empty", "bar_right_full", "loading", "bullet",
                       "prev", "pause", "play", "next", "restart", "more", "stop")

    async def ensure_emojis(self):
        """Bar/loading ke custom emojis upload na hue ho to pehle sirf zaroori ~14 jaldi upload karo, baaki peeche background mein."""
        if getattr(self, "_emoji_tried", False) or (E.bar_ready() and E.is_custom(E.LOADING)):
            return
        self._emoji_tried = True
        tools = self.bot.get_cog("EmojiTools")
        if tools:
            try:
                done, bad = await tools.sync_folder(only=set(self.PRIORITY_EMOJIS))
                print(f"[music] emojis auto-sync: {done} uploaded" + (f", failed: {bad[:3]}" if bad else ""))
                asyncio.create_task(tools.sync_folder())  # baaki emojis (categories etc.) background mein
            except Exception as exc:
                print(f"[music] emoji auto-sync failed: {exc!r}")

    @staticmethod
    def np_wait(p, track):
        """Agle piece tak kitna ruke: har piece = song ki length / 10, isliye lamba song = der se update (2s se 30s ke beech)."""
        length = getattr(track, "length", 0) or 0
        if not length:
            return 5.0
        piece = length / E.BAR_MIDS
        left = piece - (p.position % piece)
        return max(2.0, min(30.0, left / 1000 + 0.3))

    async def np_loop(self, p, track, msg):
        """Progress bar ko song ke saath live chalane wala loop (sirf tab edit karta hai jab agla piece bhare)."""
        last = E.bar_state(p.position, track.length)
        while True:
            await asyncio.sleep(self.np_wait(p, track))
            if getattr(p, "np_msg", None) is not msg:  # naya card aa gaya
                return
            gone = not p.connected
            if not gone and not self.same_track(p.current, track):
                await asyncio.sleep(2)  # track change ho raha hoga
                if getattr(p, "np_msg", None) is not msg:
                    return
                gone = p.current is None or not p.connected
                if not gone and not self.same_track(p.current, track):
                    return
            if gone:
                try:
                    await msg.delete()
                except discord.HTTPException:
                    pass
                return
            if p.paused:
                continue
            now = E.bar_state(p.position, track.length)
            if now == last:  # abhi agla piece nahi bhara - edit mat karo
                continue
            last = now
            v, f = self.np_view(p, track)
            try:
                await msg.edit(view=v, attachments=[f] if f else [])
            except discord.NotFound:
                return
            except discord.HTTPException:
                continue

    def np_view(self, player, track, color=None):
        """Returns (view, file). Card: title + thumbnail, quote (Author/Duration/Requester), progress bar image, icon buttons."""
        req = getattr(track.extras, "requester", None)
        style = self.st(player.guild.id)["style"]
        color = color if color is not None else getattr(player, "np_color", ACCENT)
        v = ui.LayoutView(timeout=None)
        if style == "minimal":
            v.add_item(ui.Container(ui.TextDisplay(f"🎶 Now playing **{track.title}** — {track.author}"), controls(player.paused), accent_colour=color))
            return v, None
        u = self.bot.get_user(req) if req else None
        name = (u.global_name or u.name) if u else "Unknown"
        b = E.MUSIC_BULLET
        title = f"### [{clean_title(track.title)}]({track.uri})" if track.uri else f"### {clean_title(track.title)}"
        info = f"> {b} **Author:** {track.author}\n> {b} **Duration:** `{human_dur(track.length)}`\n> {b} **Requester:** {name}"
        head = ui.Section(ui.TextDisplay(title), ui.TextDisplay(info), accessory=ui.Thumbnail(media=track.artwork)) if track.artwork \
            else ui.TextDisplay(f"{title}\n{info}")
        if E.bar_ready() and track.length:  # emoji progress bar: [neela left cap][pieces][right cap]
            v.add_item(ui.Container(head, sep(), ui.TextDisplay(E.emoji_bar(player.position, track.length)),
                                    controls(player.paused), accent_colour=color))
            return v, None
        v.add_item(ui.Container(head, sep(), ui.MediaGallery(discord.MediaGalleryItem(media="attachment://bar.png")),
                                controls(player.paused), accent_colour=color))
        return v, discord.File(bar_image(player.position, track.length), "bar.png")

    # ---------------- events
    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload):
        print(f"[music] Lavalink node ready: {payload.node.identifier}")

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if not self.bot.user or member.id != self.bot.user.id or before.channel == after.channel:
            return
        settings = self.st(member.guild.id)
        if not settings['stay'] or not settings['stay_channel']:
            if after.channel:
                await db.execute('INSERT OR REPLACE INTO voice_last_channels VALUES (?,?)', member.guild.id, after.channel.id)
            elif self._last_voice_ready:
                await db.execute('DELETE FROM voice_last_channels WHERE guild_id=?', member.guild.id)
            return
        if after.channel and after.channel.id == settings['stay_channel']:
            self.cancel_stay_return(member.guild.id)
        else:
            self.schedule_stay_return(member.guild)

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload):
        p = payload.player
        home = getattr(p, "home", None) if p else None
        if not home:
            return
        if (t := getattr(p, "np_task", None)) and not t.done():
            t.cancel()
        try:
            old = getattr(p, "np_msg", None)
            if old:
                p.np_msg = None
                await old.delete()
        except discord.HTTPException:
            pass
        try:
            if self.st(p.guild.id)["style"] == "embed":
                t = payload.track
                e = discord.Embed(color=WHITE, title="Now Playing", description=f"**[{t.title}]({t.uri})**\n{t.author} • `{dur(t.length)}`")
                if t.artwork:
                    e.set_thumbnail(url=t.artwork)
                v = ui.View(timeout=None)
                for item in controls(p.paused).children:
                    v.add_item(item)
                p.np_msg = await home.send(embed=e, view=v)
            else:
                await self.ensure_emojis()
                p.np_color = await artwork_color(payload.track.artwork)
                v, f = self.np_view(p, payload.track, p.np_color)
                p.np_msg = await home.send(view=v, file=f) if f else await home.send(view=v)
                if self.st(p.guild.id)["style"] != "minimal":  # bar live chalao (emoji bar ho ya image bar, dono mein)
                    old_task = getattr(p, "np_task", None)
                    if old_task and not old_task.done():
                        old_task.cancel()
                    p.np_task = asyncio.create_task(self.np_loop(p, payload.track, p.np_msg))
        except discord.HTTPException as exc:
            print(f"[music] Could not send Now Playing card: {exc!r}")
        except Exception as exc:
            print(f"[music] Now Playing card error: {type(exc).__name__}: {exc}")

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player):
        if not self.st(player.guild.id)["stay"]:
            await player.disconnect()

    async def fetch_lyrics(self, title, author, query=None):
        params = {"q": query} if query else {"track_name": clean_title(title), "artist_name": author}
        try:
            async with aiohttp.ClientSession() as sess:
                async with sess.get("https://lrclib.net/api/search", params=params) as r:
                    data = await r.json(content_type=None) if r.status == 200 else []
        except Exception:
            data = []
        hit = next((d for d in data if d.get("plainLyrics")), None)
        if not hit and not query:  # artist ke bina bhi try
            return await self.fetch_lyrics(title, author, query=f"{clean_title(title)} {author.split(',')[0]}")
        return hit

    def search_view(self, results, query, guild_id, user_id):
        """Search results + dropdown (command aur ••• panel dono use karte hain)."""
        sel = ui.Select(placeholder="Pick a song...", options=[discord.SelectOption(label=t.title[:100], description=f"{t.author} • {dur(t.length)}"[:100], value=str(n))
                                                               for n, t in enumerate(results)])

        async def pick(i):
            if i.user.id != user_id:
                return await i.response.send_message("This menu isn't for you.", ephemeral=True)
            track = results[int(sel.values[0])]
            await i.response.edit_message(view=panel(ui.TextDisplay(f"Selected **{track.title}**")))
            pl = i.guild.voice_client
            if not pl and i.user.voice:
                try:
                    pl = await i.user.voice.channel.connect(cls=wavelink.Player, self_deaf=True)
                    pl.autoplay = wavelink.AutoPlayMode.partial
                    pl.home = i.channel
                except Exception:
                    return await i.followup.send("I couldn't join your voice channel.", ephemeral=True)
            if not pl:
                return await i.followup.send("Join a voice channel first.", ephemeral=True)
            if not getattr(pl, "home", None):
                pl.home = i.channel
            text, ok = await self.add_to_queue(pl, track.uri, i.user)
            await i.followup.send(view=plain(text) if ok else error(text), allowed_mentions=discord.AllowedMentions.none())
            if ok:
                await self.kick(pl)
        sel.callback = pick
        r = ui.ActionRow()
        r.add_item(sel)
        return panel(ui.TextDisplay(f"### Search results for `{query[:50]}`\n" + "\n".join(tline(t, n + 1) for n, t in enumerate(results))), sep(), r)

    async def do_search(self, query):
        try:
            results = await wavelink.Playable.search(query)
        except Exception:
            results = None
        if not results or isinstance(results, wavelink.Playlist):
            return None
        return results[:10]

    @commands.Cog.listener()
    async def on_interaction(self, i: discord.Interaction):
        if i.type != discord.InteractionType.component:
            return
        cid = (i.data or {}).get("custom_id", "")
        if not cid.startswith("mu:"):
            return
        p: wavelink.Player = i.guild.voice_client if i.guild else None
        if not p or not i.user.voice or i.user.voice.channel != p.channel:
            return await i.response.send_message("You need to be in my voice channel.", ephemeral=True)
        act = cid[3:]
        from_panel = i.message is not None and i.message.flags.ephemeral  # ••• wale ephemeral panel se aaya?

        async def panel_refresh():
            """Panel ka text/icons + main card dono update."""
            await i.response.edit_message(view=more_view(p))
            await self.refresh_card(p)

        if act == "pause":
            await p.pause(not p.paused)
            if from_panel:
                return await panel_refresh()
            if p.current and self.st(p.guild.id)["style"] != "embed":
                v, f = self.np_view(p, p.current)
                return await i.response.edit_message(view=v, attachments=[f] if f else discord.utils.MISSING)
            msg = "Paused." if p.paused else "Resumed."
        elif act == "restart":
            await p.seek(0)
            msg = "Restarted the current track."
        elif act == "more":
            return await i.response.send_message(view=more_view(p), ephemeral=True)
        elif act == "shuffle":
            p.queue.shuffle()
            msg = "Queue shuffled."
        elif act == "queue":
            items = list(p.queue)[:10]
            body = "\n".join(tline(t, n + 1) for n, t in enumerate(items)) or "Queue is empty."
            return await i.response.send_message(view=panel(ui.TextDisplay(f"### Up next\n{body}")), ephemeral=True)
        elif act == "history":
            items = list(p.queue.history)[-10:][::-1]
            body = "\n".join(tline(t, n + 1) for n, t in enumerate(items)) or "No history yet."
            return await i.response.send_message(view=panel(ui.TextDisplay(f"### Recently played\n{body}")), ephemeral=True)
        elif act == "lyrics":
            if not p.current:
                return await i.response.send_message("Nothing is playing right now.", ephemeral=True)
            await i.response.defer(ephemeral=True)
            hit = await self.fetch_lyrics(p.current.title, p.current.author)
            if not hit:
                return await i.followup.send(view=error("No lyrics found."), ephemeral=True)
            text = hit["plainLyrics"][:3500]
            return await i.followup.send(view=panel(ui.TextDisplay(f"### {hit['trackName']} — {hit['artistName']}\n{text}")), ephemeral=True)
        elif act == "like":
            if not p.current:
                return await i.response.send_message("Nothing is playing right now.", ephemeral=True)
            t = p.current
            await db.execute("INSERT OR IGNORE INTO liked_songs VALUES (?, ?, ?, ?)", i.user.id, t.uri, t.title, t.author)
            msg = f"Added **{t.title}** to your liked songs. ❤️"
        elif act == "liked":
            rows = await db.fetchall("SELECT uri, title, author FROM liked_songs WHERE user_id=?", i.user.id)
            body = "\n".join(f"`{n}.` [{t[:60]}]({u}) — {a[:30]}" for n, (u, t, a) in enumerate(rows[:15], 1))
            return await i.response.send_message(view=panel(ui.TextDisplay(f"### ❤️ Liked Songs [{len(rows)}]\n{body or 'No liked songs yet.'}")), ephemeral=True)
        elif act == "similar":
            if not p.current:
                return await i.response.send_message("Nothing is playing right now.", ephemeral=True)
            await i.response.defer(ephemeral=True)
            n = await self.queue_similar(p, i.user)
            return await i.followup.send(f"Added **{n}** similar songs to the queue." if n else "Couldn't find similar songs.", ephemeral=True)
        elif act == "add":
            async def done(inter, vals):
                await inter.response.defer(ephemeral=True)
                pl = inter.guild.voice_client
                if not pl:
                    return await inter.followup.send("I'm not in a voice channel anymore.", ephemeral=True)
                text, ok = await self.add_to_queue(pl, vals[0], inter.user)
                await inter.followup.send(view=plain(text) if ok else error(text), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                if ok:
                    await self.kick(pl)
            return await i.response.send_modal(TextModal("Add a song", [("Song name or URL", "", False, True)], done))
        elif act == "search":
            async def done(inter, vals):
                await inter.response.defer(ephemeral=True)
                res = await self.do_search(vals[0])
                if not res:
                    return await inter.followup.send(view=error("No results found."), ephemeral=True)
                await inter.followup.send(view=self.search_view(res, vals[0], inter.guild.id, inter.user.id), ephemeral=True)
            return await i.response.send_modal(TextModal("Search a song", [("Song name", "", False, True)], done))
        elif act == "volume":
            async def done(inter, vals):
                if not vals[0].strip().isdigit():
                    return await inter.response.send_message("Enter a number between 0 and 150.", ephemeral=True)
                vol = max(0, min(150, int(vals[0])))
                pl = inter.guild.voice_client
                if pl:
                    pl.vol = vol
                    await pl.set_volume(vol)
                await inter.response.send_message(f"Volume: **{vol}%**", ephemeral=True)
            return await i.response.send_modal(TextModal("Volume", [("Volume (0-150)", str(getattr(p, "vol", 80)), False, True)], done))
        elif act == "skip":
            await p.skip(force=True)
            msg = "Skipped."
        elif act == "stop":
            p.queue.clear()
            await p.stop()
            if not self.st(p.guild.id)["stay"]:
                await p.disconnect()
            return await i.response.send_message("Playback has been stopped.", ephemeral=True)
        elif act == "loop":
            p.queue.mode = {wavelink.QueueMode.normal: wavelink.QueueMode.loop, wavelink.QueueMode.loop: wavelink.QueueMode.loop_all}.get(p.queue.mode, wavelink.QueueMode.normal)
            msg = f"Loop: **{ {wavelink.QueueMode.normal: 'off', wavelink.QueueMode.loop: 'track', wavelink.QueueMode.loop_all: 'queue'}[p.queue.mode] }**"
        else:  # prev
            if not p.queue.history or len(p.queue.history) < 2:
                return await i.response.send_message("No previous track.", ephemeral=True)
            prev = p.queue.history[-2]
            p.queue.put_at(0, prev)
            await p.skip(force=True)
            msg = "Playing previous track."
        await i.response.send_message(msg, ephemeral=True)

    async def queue_similar(self, p, user):
        t = p.current
        q = f"https://www.youtube.com/watch?v={t.identifier}&list=RD{t.identifier}" if t.source == "youtube" else f"{t.author} {t.title} mix"
        try:
            res = await wavelink.Playable.search(q)
        except Exception:
            res = None
        tracks = (res.tracks if isinstance(res, wavelink.Playlist) else res or [])[1:11]
        for x in tracks:
            x.extras = {"requester": user.id}
        p.queue.put(tracks)
        return len(tracks)

    # ================= COMMANDS =================
    @commands.command(name="play", aliases=["p"], extras={"perm": "None", "usage": "play <song|url>"})
    async def play(self, ctx, *, query: str):
        """Play a song or playlist (YouTube, Spotify, SoundCloud and more)."""
        query, source, position = parse_music_query(query)
        if not query:
            return await show_usage(ctx)
        if p := await self.get_player(ctx):
            await self.enqueue(ctx, p, query, source, position)

    @commands.command(name="playnow", aliases=["pn"], extras={"perm": "None", "usage": "playnow <song|url>"})
    async def playnow(self, ctx, *, query: str):
        """Play a song or playlist ahead of the existing queue."""
        query, source, _ = parse_music_query(query)
        if not query:
            return await show_usage(ctx)
        p = await self.get_player(ctx)
        if not p:
            return
        try:
            result = await wavelink.Playable.search(query, source=source) if source else await wavelink.Playable.search(query)
        except Exception:
            result = None
        if not result:
            return await ctx.send(view=error("No results found."))
        tracks = list(result.tracks) if isinstance(result, wavelink.Playlist) else [result[0]]
        if not tracks:
            return await ctx.send(view=error("No results found."))
        for track in reversed(tracks):
            track.extras = {"requester": ctx.author.id}
            p.queue.put_at(0, track)
        if p.playing or p.paused:
            await p.skip(force=True)
        else:
            await self.kick(p)
        await ctx.send(view=success(f"Playing **{len(tracks)}** track{'s' if len(tracks) != 1 else ''} next."))

    @commands.command(name="spotify", aliases=["sp"], extras={"perm": "None", "usage": "spotify <song>"})
    async def spotify(self, ctx, *, query: str):
        """Search and play from Spotify (needs LavaSrc on Lavalink)."""
        if p := await self.get_player(ctx):
            await self.enqueue(ctx, p, query, source="spsearch")

    async def music_search(self, ctx, query: str):
        """Search and pick a song from results."""
        results = await self.do_search(query)
        if not results:
            return await ctx.send(view=error("No results found."))
        await ctx.send(view=self.search_view(results, query, ctx.guild.id, ctx.author.id))

    @commands.command(name="similar", extras={"perm": "None"})
    async def similar(self, ctx):
        """Queue songs similar to the current one."""
        p = await self.get_player(ctx, connect=False)
        if not p or not p.current:
            return
        n = await self.queue_similar(p, ctx.author)
        await ctx.send(view=success(f"Added **{n}** similar songs to the queue.") if n else error("Couldn't find similar songs."))

    @commands.command(name="nowplaying", aliases=["np", "current", "playing"], extras={"perm": "None"})
    async def nowplaying(self, ctx):
        """Show the current song."""
        p: wavelink.Player = ctx.voice_client
        if not p or not p.current:
            mention = getattr(ctx.author, 'mention', '')
            return await ctx.send(view=neutral_box(ui.TextDisplay(f'{E.UI_WARNING} {mention} · Nothing is playing.')),
                                  allowed_mentions=discord.AllowedMentions.none())
        v, f = self.np_view(p, p.current)
        await ctx.send(view=v, file=f) if f else await ctx.send(view=v)

    @commands.command(name="queue", aliases=["q"], extras={"perm": "None", "usage": "queue [page]"})
    async def queue(self, ctx, page: int = 1):
        """Show the queue."""
        p: wavelink.Player = ctx.voice_client
        if not p or (not p.current and p.queue.is_empty):
            return await ctx.send(view=error("The queue is empty."))
        items = list(p.queue)
        pages = max(1, (len(items) + 9) // 10)
        page = max(1, min(page, pages))
        body = "\n".join(tline(t, n) for n, t in enumerate(items[(page - 1) * 10: page * 10], (page - 1) * 10 + 1)) or "Nothing up next."
        total = sum(t.length or 0 for t in items)
        await ctx.send(view=panel(ui.TextDisplay(f"### Queue — {len(items)} tracks • `{dur(total)}`\n**Now:** {tline(p.current) if p.current else 'Nothing'}\n\n{body}\n-# Page {page}/{pages}"), timeout=None))

    @commands.command(name='recent')
    async def recent(self, ctx):
        """Show recently played tracks."""
        player = ctx.voice_client
        if not player:
            return await ctx.send(view=error('Nothing is playing.'))
        items = list(player.queue.history)
        if items and player.current and items[-1] is player.current:
            items.pop()
        if not items:
            return await ctx.send(view=error('No play history yet.'))
        body = '\n'.join(tline(track, index) for index, track in enumerate(reversed(items[-10:]), 1))
        await ctx.send(view=panel(ui.TextDisplay(f'### Recently Played\n{body}'), timeout=None))

    @commands.command(name="skip", aliases=["next"], extras={"perm": "None"})
    async def skip(self, ctx):
        """Skip the current song."""
        if p := await self.get_player(ctx, connect=False):
            await p.skip(force=True)
            await ctx.send(view=success("Skipped."))

    @commands.command(name="skipto", extras={"perm": "None", "usage": "skipto <position>"})
    async def skipto(self, ctx, position: int):
        """Skip to a position in the queue."""
        if p := await self.get_player(ctx, connect=False):
            if not 1 <= position <= len(p.queue):
                return await show_usage(ctx)
            for _ in range(position - 1):
                p.queue.delete(0)
            await p.skip(force=True)
            await ctx.send(view=success(f"Skipped to position **{position}**."))

    @commands.command(name="previous", aliases=["prev", "back"], extras={"perm": "None"})
    async def previous(self, ctx):
        """Play the previous song."""
        if p := await self.get_player(ctx, connect=False):
            if len(p.queue.history) < 2:
                return await ctx.send(view=error("No previous track."))
            p.queue.put_at(0, p.queue.history[-2])
            await p.skip(force=True)
            await ctx.send(view=success("Playing the previous track."))

    @commands.command(name="pause", extras={"perm": "None"})
    async def pause(self, ctx):
        """Pause the music."""
        if p := await self.get_player(ctx, connect=False):
            await p.pause(True)
            await ctx.send(view=success("Paused."))

    @commands.command(name="resume", extras={"perm": "None"})
    async def resume(self, ctx):
        """Resume the music."""
        if p := await self.get_player(ctx, connect=False):
            await p.pause(False)
            await ctx.send(view=success("Resumed."))

    @commands.command(name="stop", extras={"perm": "None"})
    async def stop(self, ctx):
        """Stop music and clear the queue."""
        if p := await self.get_player(ctx, connect=False):
            p.queue.clear()
            await p.stop()
            if not self.st(ctx.guild.id)["stay"]:
                await p.disconnect()
            await ctx.send(view=plain(f"{ctx.author.mention}: Playback has been `stopped` — disconnected from the **music player**", WHITE),
                           allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="volume", aliases=["vol"], extras={"perm": "None", "usage": "volume <0-150>"})
    async def volume(self, ctx, level: int = None):
        """Set the volume."""
        if p := await self.get_player(ctx, connect=False):
            if level is None:
                return await ctx.send(view=success(f"Volume is **{p.volume}%**."))
            level = max(0, min(level, 150))
            await p.set_volume(level)
            p.vol = level
            await ctx.send(view=success(f"Volume set to **{level}%**."))

    @commands.command(name="seek", extras={"perm": "None", "usage": "seek <1:30|90s>"})
    async def seek(self, ctx, position: str):
        """Seek to a time in the song."""
        if p := await self.get_player(ctx, connect=False):
            if ":" in position:
                parts = [int(x) for x in position.split(":")]
                secs = sum(v * 60 ** n for n, v in enumerate(reversed(parts)))
            else:
                secs = timeparse.parse(position if not position.isdigit() else position + "s") or 0
            if not p.current or not p.current.is_seekable:
                return await ctx.send(view=error("This track can't be seeked."))
            await p.seek(secs * 1000)
            await ctx.send(view=success(f"Seeked to **{dur(secs * 1000)}**."))

    async def seek_relative(self, ctx, seconds, direction):
        if seconds < 1:
            return await ctx.send(view=error("Choose a positive number of seconds."))
        p = await self.get_player(ctx, connect=False)
        if not p:
            return
        if not p.current or not p.current.is_seekable:
            return await ctx.send(view=error("This track can't be seeked."))
        position = max(0, p.position + direction * seconds * 1000)
        if p.current.length:
            position = min(position, p.current.length)
        await p.seek(position)
        await ctx.send(view=success(f"Seeked to **{dur(position)}**."))

    @commands.command(name="forward", aliases=["ff"], extras={"usage": "forward [seconds]"})
    async def forward(self, ctx, seconds: int = 10):
        """Move forward in the current track."""
        await self.seek_relative(ctx, seconds, 1)

    @commands.command(name="rewind", aliases=["rw"], extras={"usage": "rewind [seconds]"})
    async def rewind(self, ctx, seconds: int = 10):
        """Move backward in the current track."""
        await self.seek_relative(ctx, seconds, -1)

    @commands.command(name="replay")
    async def replay(self, ctx):
        """Restart the current track."""
        p = await self.get_player(ctx, connect=False)
        if not p:
            return
        if not p.current or not p.current.is_seekable:
            return await ctx.send(view=error("This track can't be seeked."))
        await p.seek(0)
        await ctx.send(view=success("Restarted the track."))

    @commands.command(name="preset", aliases=["filters"], extras={"usage": "preset <name|8d|clear>"})
    async def preset(self, ctx, name: str = None):
        """Apply an equalizer preset or the 8D rotation effect."""
        p = await self.get_player(ctx, connect=False)
        if not p:
            return
        name = (name or "").lower()
        if not name:
            return await ctx.send(view=plain("Presets: " + ", ".join(MUSIC_EQ) + ", 8d, clear"))
        if name in ("clear", "off", "reset", "none"):
            await p.set_filters(wavelink.Filters())
            return await ctx.send(view=success("Audio filters cleared."))
        filters = p.filters
        if name == "8d":
            enabled = not filters.rotation.payload.get("rotationHz")
            if enabled:
                filters.rotation.set(rotation_hz=0.2)
            else:
                filters.rotation.reset()
            await p.set_filters(filters)
            return await ctx.send(view=success(f"8D effect **{'enabled' if enabled else 'disabled'}**."))
        if name not in MUSIC_EQ:
            return await ctx.send(view=error("Unknown preset."))
        # Lavalink's supported equalizer range is -0.25 to 1.0.
        bands = [{"band": index, "gain": max(-.25, min(1.0, gain))} for index, gain in enumerate(MUSIC_EQ[name])]
        filters.equalizer.set(bands=bands)
        await p.set_filters(filters)
        await ctx.send(view=success(f"Applied **{name}** preset."))

    @commands.command(name="loop", aliases=["repeat"], extras={"perm": "None", "usage": "loop [track|queue|off]"})
    async def loop(self, ctx, mode: str = None):
        """Loop the track or the queue."""
        if p := await self.get_player(ctx, connect=False):
            m = {"track": wavelink.QueueMode.loop, "song": wavelink.QueueMode.loop, "queue": wavelink.QueueMode.loop_all, "all": wavelink.QueueMode.loop_all,
                 "off": wavelink.QueueMode.normal}.get((mode or "").lower())
            p.queue.mode = m if m is not None else {wavelink.QueueMode.normal: wavelink.QueueMode.loop, wavelink.QueueMode.loop: wavelink.QueueMode.loop_all}.get(p.queue.mode, wavelink.QueueMode.normal)
            name = {wavelink.QueueMode.normal: "off", wavelink.QueueMode.loop: "track", wavelink.QueueMode.loop_all: "queue"}[p.queue.mode]
            await ctx.send(view=success(f"Loop is now **{name}**."))

    @commands.command(name="shuffle", extras={"perm": "None"})
    async def shuffle(self, ctx):
        """Shuffle the queue."""
        if p := await self.get_player(ctx, connect=False):
            p.queue.shuffle()
            await ctx.send(view=success("Shuffled the queue."))

    @commands.command(name="move", aliases=["movetrack", "mt"], extras={"perm": "None", "usage": "move <from> <to>"})
    async def move(self, ctx, frm: int, to: int):
        """Move a song in the queue."""
        if p := await self.get_player(ctx, connect=False):
            n = len(p.queue)
            if not (1 <= frm <= n and 1 <= to <= n):
                return await show_usage(ctx)
            t = p.queue[frm - 1]
            p.queue.delete(frm - 1)
            p.queue.put_at(to - 1, t)
            await ctx.send(view=success(f"Moved **{t.title}** to position **{to}**."))

    @commands.command(name="remove", aliases=["rm"], extras={"perm": "None", "usage": "remove <position>"})
    async def remove(self, ctx, position: int):
        """Remove a song from the queue."""
        if p := await self.get_player(ctx, connect=False):
            if not 1 <= position <= len(p.queue):
                return await show_usage(ctx)
            t = p.queue[position - 1]
            p.queue.delete(position - 1)
            await ctx.send(view=success(f"Removed **{t.title}**."))

    @commands.command(name="clear", aliases=["clearqueue", "cq"], extras={"perm": "None"})
    async def clear(self, ctx):
        """Clear the queue."""
        if p := await self.get_player(ctx, connect=False):
            p.queue.clear()
            await ctx.send(view=success("Cleared the queue."))

    @commands.command(name="grab", aliases=["save"], extras={"perm": "None"})
    async def grab(self, ctx):
        """DM yourself the current song."""
        p: wavelink.Player = ctx.voice_client
        if not p or not p.current:
            return await ctx.send(view=error("Nothing is playing right now."))
        t = p.current
        e = discord.Embed(color=WHITE, title=t.title, url=t.uri, description=f"{t.author} • `{dur(t.length)}`\nFrom **{ctx.guild.name}**")
        if t.artwork:
            e.set_thumbnail(url=t.artwork)
        try:
            await ctx.author.send(embed=e)
            await ctx.send(view=success("Sent the song to your DMs."))
        except discord.HTTPException:
            await ctx.send(view=error("I couldn't DM you."))

    @commands.command(name="join", aliases=["connect"], extras={"perm": "None"})
    async def join(self, ctx):
        """Join your voice channel."""
        if ctx.voice_client:
            return await ctx.send(view=error("I'm already in a voice channel."))
        if await self.get_player(ctx):
            await ctx.send(view=success(f"Joined {ctx.author.voice.channel.mention}."))

    @commands.command(name="leave", aliases=["dc", "disconnect"], extras={"perm": "None"})
    async def leave(self, ctx):
        """Leave the voice channel."""
        if p := await self.get_player(ctx, connect=False):
            await p.disconnect()
            await ctx.send(view=success("Left the voice channel."))

    @commands.command(name="rejoin", extras={"perm": "None"})
    async def rejoin(self, ctx):
        """Rejoin the voice channel (keeps the queue)."""
        p: wavelink.Player = ctx.voice_client
        if not p or not ctx.author.voice:
            return await ctx.send(view=error("Join a voice channel first."))
        await p.move_to(ctx.author.voice.channel)
        await ctx.send(view=success(f"Rejoined {ctx.author.voice.channel.mention}."))

    @commands.command(name="forcefix", extras={"perm": "None"})
    async def forcefix(self, ctx):
        """Fix stuck audio by reconnecting the player."""
        p: wavelink.Player = ctx.voice_client
        if not p or not ctx.author.voice:
            return await ctx.send(view=error("Join a voice channel first."))
        cur, pos, queue, home = p.current, p.position, list(p.queue), getattr(p, "home", ctx.channel)
        await p.disconnect()
        np = await self.get_player(ctx)
        if np:
            np.home = home
            np.queue.put(queue)
            if cur:
                await np.play(cur, start=pos)
            await ctx.send(view=success("Reconnected and fixed the player."))

    @commands.command(name="247", aliases=["24/7"], extras={"perm": "Manage Server", "usage": "247 [on|off|status|channel]"})
    @commands.has_permissions(manage_guild=True)
    async def stay(self, ctx, *, target: str = None):
        """Stay in a voice channel without needing the music server."""
        guild = ctx.guild
        argument = (target or '').strip()
        option = argument.casefold()
        async with self.stay_lock(guild.id):
            settings = self.st(guild.id)
            if option in ('', 'status'):
                text = (f"24/7 is set to <#{settings['stay_channel']}>." if settings['stay'] and settings['stay_channel']
                        else 'No 24/7 voice channel is set. Use `247 on` or `247 #voice_channel`.')
                return await ctx.send(view=success(text), allowed_mentions=discord.AllowedMentions.none())
            if option == 'off':
                self.cancel_stay_return(guild.id)
                settings['stay'], settings['stay_channel'] = False, None
                await self.save_st(guild.id)
                if guild.voice_client:
                    guild.voice_client.inactive_timeout = 300
                elif guild.me and guild.me.voice and guild.me.voice.channel:
                    try:
                        await guild.change_voice_state(channel=None)
                    except (discord.HTTPException, discord.ClientException, OSError):
                        return await ctx.send(view=error('24/7 is off, but I could not leave the voice channel.'))
                return await ctx.send(view=success('24/7 mode **disabled**.'))

            if option == 'on':
                channel = ctx.author.voice.channel if ctx.author.voice else None
            else:
                match = re.fullmatch(r'<#(\d{15,20})>|(\d{15,20})', argument)
                if match:
                    channel = guild.get_channel(int(match.group(1) or match.group(2)))
                else:
                    matches = [ch for ch in guild.channels if self.can_stay_in(guild, ch)
                               and ch.name.casefold() == option
                               and ch.permissions_for(ctx.author).view_channel
                               and ch.permissions_for(ctx.author).connect]
                    if len(matches) > 1:
                        return await ctx.send(view=error('More than one voice channel has that name. Use a mention or ID.'))
                    channel = matches[0] if matches else None
            if not channel or channel.type not in (discord.ChannelType.voice, discord.ChannelType.stage_voice):
                return await ctx.send(view=error('Choose a voice channel with `247 #voice_channel` or join one and use `247 on`.'))
            permissions = channel.permissions_for(ctx.author)
            if not permissions.view_channel or not permissions.connect:
                return await ctx.send(view=error('You need permission to view and join that voice channel.'))
            if not self.can_stay_in(guild, channel):
                return await ctx.send(view=error('I need permission to view and connect to that voice channel.'))

            self.cancel_stay_return(guild.id)
            settings['stay'], settings['stay_channel'] = True, channel.id
            await self.save_st(guild.id)
            if guild.voice_client:
                guild.voice_client.inactive_timeout = None
            current = guild.me.voice.channel if guild.me and guild.me.voice else None
            if current != channel:
                try:
                    await guild.change_voice_state(channel=channel, self_deaf=True)
                except (discord.HTTPException, discord.ClientException, OSError):
                    return await ctx.send(view=error('24/7 was saved, but I could not join that voice channel.'))
            await ctx.send(view=success(f'24/7 mode **enabled** in {channel.mention}.'))

    @commands.command(name="autoplay", aliases=["automix"], extras={"perm": "None"})
    async def autoplay(self, ctx, state: str = None):
        """Toggle autoplay (keeps playing related songs)."""
        if p := await self.get_player(ctx, connect=False):
            if state and state.lower() not in ("on", "off", "true", "false", "enable", "disable"):
                return await ctx.send(view=error("Choose on or off."))
            on = state.lower() in ("on", "true", "enable") if state else p.autoplay != wavelink.AutoPlayMode.enabled
            p.autoplay = wavelink.AutoPlayMode.enabled if on else wavelink.AutoPlayMode.partial
            await ctx.send(view=success(f"Autoplay **{'enabled' if on else 'disabled'}**."))

    @commands.command(name="fairplay", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def fairplay(self, ctx):
        """Toggle fairplay (songs from each user take turns)."""
        s = self.st(ctx.guild.id)
        s["fair"] = not s["fair"]
        await self.save_st(ctx.guild.id)
        await ctx.send(view=success(f"Fairplay **{'enabled' if s['fair'] else 'disabled'}**."))

    @commands.command(name="npstyle", extras={"perm": "Manage Server", "usage": "npstyle <container|embed|minimal>"})
    @commands.has_permissions(manage_guild=True)
    async def npstyle(self, ctx, style: str = None):
        """Change the now playing message style."""
        if not style or style.lower() not in STYLES:
            return await show_usage(ctx)
        self.st(ctx.guild.id)["style"] = style.lower()
        await self.save_st(ctx.guild.id)
        await ctx.send(view=success(f"Now playing style set to **{style.lower()}**."))

    @commands.command(name="lyrics", extras={"perm": "None", "usage": "lyrics [song]"})
    async def lyrics(self, ctx, *, query: str = None):
        """Get lyrics for the current or a given song."""
        p: wavelink.Player = ctx.voice_client
        if not query:
            if not p or not p.current:
                return await show_usage(ctx)
            hit = await self.fetch_lyrics(p.current.title, p.current.author)
        else:
            hit = await self.fetch_lyrics("", "", query=query)
        if not hit:
            return await ctx.send(view=error("No lyrics found."))
        text = hit["plainLyrics"]
        if len(text) > 3500:
            text = text[:3500] + "\n..."
        await ctx.send(view=panel(ui.TextDisplay(f"### {hit['trackName']} — {hit['artistName']}\n{text}"), timeout=None))

    # ---------------- liked songs
    @commands.command(name="like", extras={"perm": "None"})
    async def like(self, ctx):
        """Like the current song."""
        p: wavelink.Player = ctx.voice_client
        if not p or not p.current:
            return await ctx.send(view=error("Nothing is playing right now."))
        t = p.current
        await db.execute("INSERT OR IGNORE INTO liked_songs VALUES (?, ?, ?, ?)", ctx.author.id, t.uri, t.title, t.author)
        await ctx.send(view=success(f"Added **{t.title}** to your liked songs. ❤️"))

    @commands.command(name="dislike", aliases=["unlike"], extras={"perm": "None"})
    async def dislike(self, ctx):
        """Remove the current song from your liked songs."""
        p: wavelink.Player = ctx.voice_client
        if not p or not p.current:
            return await ctx.send(view=error("Nothing is playing right now."))
        await db.execute("DELETE FROM liked_songs WHERE user_id=? AND uri=?", ctx.author.id, p.current.uri)
        await ctx.send(view=success(f"Removed **{p.current.title}** from your liked songs."))

    @commands.command(name="showliked", aliases=["liked"], extras={"perm": "None"})
    async def showliked(self, ctx):
        """Show your liked songs."""
        rows = await db.fetchall("SELECT uri, title, author FROM liked_songs WHERE user_id=?", ctx.author.id)
        body = "\n".join(f"`{n}.` [{t[:60]}]({u}) — {a[:30]}" for n, (u, t, a) in enumerate(rows[:25], 1))
        await ctx.send(view=panel(ui.TextDisplay(f"### ❤️ Liked Songs [{len(rows)}]\n{body or 'You have no liked songs yet. Use `like` while a song plays.'}"), timeout=None))

    @commands.command(name="playliked", extras={"perm": "None"})
    async def playliked(self, ctx):
        """Queue all your liked songs."""
        rows = await db.fetchall("SELECT uri FROM liked_songs WHERE user_id=?", ctx.author.id)
        if not rows:
            return await ctx.send(view=error("You have no liked songs yet."))
        p = await self.get_player(ctx)
        if not p:
            return
        added = 0
        for (uri,) in rows[:100]:
            try:
                res = await wavelink.Playable.search(uri)
            except Exception:
                continue
            if res and not isinstance(res, wavelink.Playlist):
                res[0].extras = {"requester": ctx.author.id}
                p.queue.put(res[0])
                added += 1
        if not p.playing and not p.queue.is_empty:
            await p.play(p.queue.get())
        await ctx.send(view=success(f"Queued **{added}** liked songs."))

    @commands.command(name="clearliked", extras={"perm": "None"})
    async def clearliked(self, ctx):
        """Clear your liked songs."""
        await db.execute("DELETE FROM liked_songs WHERE user_id=?", ctx.author.id)
        await ctx.send(view=success("Your liked songs have been cleared."))


async def setup(bot):
    await bot.add_cog(Music(bot))
