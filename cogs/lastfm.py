import os
import io
import asyncio
import aiohttp
import discord
from discord import ui
from discord.ext import commands
from PIL import Image, ImageDraw
from utils import db
from utils.ui import error, success, ACCENT, WHITE
from utils.rankcard import _font
from utils.components import panel

KEY = os.getenv("LASTFM_API_KEY", "")
API = "https://ws.audioscrobbler.com/2.0/"
PERIODS = {"7d": "7day", "week": "7day", "1m": "1month", "month": "1month", "3m": "3month", "6m": "6month", "1y": "12month", "year": "12month", "all": "overall"}


class LastFm(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.session = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        await db.execute("CREATE TABLE IF NOT EXISTS lastfm (user_id INTEGER PRIMARY KEY, username TEXT)")

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    async def call(self, method, **params):
        if not KEY:
            raise RuntimeError("`LASTFM_API_KEY` is not set in `.env` (free key: last.fm/api/account/create).")
        async with self.session.get(API, params={"method": method, "api_key": KEY, "format": "json", **params}) as r:
            d = await r.json(content_type=None)
        if "error" in d:
            raise RuntimeError(d.get("message", "Last.fm error"))
        return d

    async def user_of(self, ctx, member):
        member = member or ctx.author
        r = await db.fetchone("SELECT username FROM lastfm WHERE user_id=?", member.id)
        if not r:
            await ctx.send(view=error(f"{'You have' if member == ctx.author else f'**{member.display_name}** has'} not linked Last.fm. Use `lastfm login <username>`."))
        return r[0] if r else None

    @commands.group(name="lastfm", aliases=["fm", "lf"], invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def lastfm(self, ctx):
        """Connect a Last.fm account, check recent listening, and view top album charts."""
        await ctx.invoke(self.bot.get_command("help"), command="lastfm")

    @lastfm.command(name="login", aliases=["set", "link"], extras={"usage": "lastfm login <username>"})
    async def fm_login(self, ctx, username: str):
        """Link your Last.fm account."""
        try:
            d = await self.call("user.getinfo", user=username)
        except RuntimeError as e:
            return await ctx.send(view=error(str(e)))
        await db.execute("INSERT OR REPLACE INTO lastfm VALUES (?, ?)", ctx.author.id, d["user"]["name"])
        await ctx.send(view=success(f"Linked your Last.fm account **{d['user']['name']}**."))

    @lastfm.command(name="logout", aliases=["unlink", "unset"])
    async def fm_logout(self, ctx):
        """Unlink your Last.fm account."""
        await db.execute("DELETE FROM lastfm WHERE user_id=?", ctx.author.id)
        await ctx.send(view=success("Your Last.fm account has been unlinked."))

    @lastfm.command(name="now", aliases=["np"], extras={"usage": "lastfm now [@user]"})
    async def fm_now(self, ctx, member: discord.Member = None):
        """What you're listening to right now."""
        if not (u := await self.user_of(ctx, member)):
            return
        try:
            tracks = (await self.call("user.getrecenttracks", user=u, limit=1))["recenttracks"]["track"]
        except RuntimeError as e:
            return await ctx.send(view=error(str(e)))
        if not tracks:
            return await ctx.send(view=error("No scrobbles yet."))
        t = tracks[0]
        live = t.get("@attr", {}).get("nowplaying") == "true"
        art = next((i["#text"] for i in reversed(t.get("image", [])) if i.get("#text")), None)
        text = f"### {'🎧 Now Playing' if live else '🕐 Last Played'} — {u}\n**[{t['name']}]({t['url']})**\nby **{t['artist']['#text']}**" + \
               (f"\non *{t['album']['#text']}*" if t.get("album", {}).get("#text") else "")
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.Section(ui.TextDisplay(text), accessory=ui.Thumbnail(media=art)) if art else ui.TextDisplay(text), accent_colour=ACCENT))
        await ctx.send(view=v)

    @lastfm.command(name="recent", extras={"usage": "lastfm recent [@user]"})
    async def fm_recent(self, ctx, member: discord.Member = None):
        """Your recent scrobbles."""
        if not (u := await self.user_of(ctx, member)):
            return
        try:
            tracks = (await self.call("user.getrecenttracks", user=u, limit=10))["recenttracks"]["track"]
        except RuntimeError as e:
            return await ctx.send(view=error(str(e)))
        body = "\n".join(f"`{n}.` **[{t['name'][:50]}]({t['url']})** — {t['artist']['#text'][:30]}" + (" 🎧" if t.get("@attr", {}).get("nowplaying") else "")
                         for n, t in enumerate(tracks[:10], 1))
        await ctx.send(view=panel(ui.TextDisplay(f"### Recent Tracks — {u}\n{body or 'No scrobbles yet.'}"), timeout=None))

    @lastfm.command(name="chart", aliases=["collage"], extras={"usage": "lastfm chart [7d|1m|3m|6m|1y|all] [@user]"})
    async def fm_chart(self, ctx, period: str = "7d", member: discord.Member = None):
        """3x3 top album chart image."""
        if not (u := await self.user_of(ctx, member)):
            return
        p = PERIODS.get(period.lower(), "7day")
        async with ctx.typing():
            try:
                albums = (await self.call("user.gettopalbums", user=u, period=p, limit=9))["topalbums"]["album"]
            except RuntimeError as e:
                return await ctx.send(view=error(str(e)))
            if not albums:
                return await ctx.send(view=error("No albums for that period."))

            async def cover(a):
                url = next((i["#text"] for i in reversed(a.get("image", [])) if i.get("#text")), None)
                if url:
                    try:
                        async with self.session.get(url) as r:
                            return Image.open(io.BytesIO(await r.read())).convert("RGB").resize((300, 300))
                    except Exception:
                        pass
                return Image.new("RGB", (300, 300), (40, 40, 45))
            covers = await asyncio.gather(*(cover(a) for a in albums))

            def build():
                img = Image.new("RGB", (900, 900), (20, 20, 22))
                d = ImageDraw.Draw(img)
                f = _font(18, True)
                for n, (a, c) in enumerate(zip(albums, covers)):
                    x, y = (n % 3) * 300, (n // 3) * 300
                    img.paste(c, (x, y))
                    d.rectangle((x, y + 250, x + 300, y + 300), fill=(0, 0, 0))
                    d.text((x + 8, y + 254), a["name"][:28], font=f, fill="white")
                    d.text((x + 8, y + 276), a["artist"]["name"][:30], font=_font(15), fill=(190, 190, 190))
                buf = io.BytesIO()
                img.save(buf, "PNG")
                buf.seek(0)
                return buf
            buf = await asyncio.to_thread(build)
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"### {u}'s Top Albums — {p}"), ui.MediaGallery(discord.MediaGalleryItem(media="attachment://chart.png")), accent_colour=ACCENT))
        await ctx.send(view=v, file=discord.File(buf, "chart.png"))

    @lastfm.command(name="profile", extras={"usage": "lastfm profile [@user]"})
    async def fm_profile(self, ctx, member: discord.Member = None):
        """Your Last.fm profile."""
        if not (u := await self.user_of(ctx, member)):
            return
        try:
            d = (await self.call("user.getinfo", user=u))["user"]
            top = (await self.call("user.gettopartists", user=u, period="overall", limit=3))["topartists"]["artist"]
        except RuntimeError as e:
            return await ctx.send(view=error(str(e)))
        e = discord.Embed(color=WHITE, title=d["name"], url=d["url"])
        e.add_field(name="Scrobbles", value=f"{int(d.get('playcount', 0)):,}")
        e.add_field(name="Artists", value=f"{int(d.get('artist_count', 0)):,}")
        e.add_field(name="Since", value=f"<t:{d['registered']['unixtime']}:D>")
        if top:
            e.add_field(name="Top Artists", value="\n".join(f"{a['name']} ({int(a['playcount']):,})" for a in top), inline=False)
        img = next((i["#text"] for i in reversed(d.get("image", [])) if i.get("#text")), None)
        if img:
            e.set_thumbnail(url=img)
        await ctx.send(embed=e)

    async def top_items(self, ctx, category):
        username = await self.user_of(ctx, None)
        if not username:
            return
        try:
            response = await self.call(f'user.gettop{category}', user=username, limit=10)
        except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
            return await ctx.send(view=error(str(exc) if isinstance(exc, RuntimeError) else 'Last.fm is unavailable.'))
        payload = response.get(f'top{category}', {}) if isinstance(response, dict) else {}
        items = payload.get(category[:-1], []) if isinstance(payload, dict) else []
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            items = []
        lines = []
        for index, item in enumerate(items[:10], 1):
            if not isinstance(item, dict):
                continue
            name = discord.utils.escape_markdown(str(item.get('name') or 'Unknown'))[:100]
            artist = item.get('artist') if isinstance(item.get('artist'), dict) else {}
            by = f" by {discord.utils.escape_markdown(str(artist.get('name') or 'Unknown'))[:100]}" if category != 'artists' else ''
            plays = discord.utils.escape_markdown(str(item.get('playcount') or '0'))[:20]
            lines.append(f'`{index}.` **{name}**{by} — {plays} plays')
        await ctx.send(view=panel(ui.TextDisplay(f'### Top {category.title()} — {discord.utils.escape_markdown(username)}\n' + ('\n'.join(lines) or 'No data found.')), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='topartists', aliases=['ta'])
    async def topartists(self, ctx):
        """Show your most played Last.fm artists."""
        await self.top_items(ctx, 'artists')

    @commands.command(name='toptracks', aliases=['tt'])
    async def toptracks(self, ctx):
        """Show your most played Last.fm tracks."""
        await self.top_items(ctx, 'tracks')

    @commands.command(name='topalbums', aliases=['tal'])
    async def topalbums(self, ctx):
        """Show your most played Last.fm albums."""
        await self.top_items(ctx, 'albums')

    @commands.command(name='fmprofile', aliases=['fmp'])
    async def fmprofile(self, ctx, member: discord.Member = None):
        """Show a linked Last.fm profile."""
        await LastFm.fm_profile.callback(self, ctx, member)


async def setup(bot):
    await bot.add_cog(LastFm(bot))
