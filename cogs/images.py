import os
import re
import asyncio
import urllib.parse
import aiohttp
import discord
from discord import ui
from discord.ext import commands
from cogs.help import show_usage
from utils import imgtools as T
from utils.ui import error, success, ACCENT

REMOVEBG_KEY = os.getenv("REMOVEBG_KEY", "")
MEME_DIR = "data/memes"  # data/memes/sadcat.png, poo.png — apni base images daal sakte ho
CUSTOM_EMOJI = re.compile(r"<(a?):(\w+):(\d+)>")


def memegen(template, *lines):
    def enc(s):
        s = s.strip() or "_"
        for a, b in (("_", "__"), ("-", "--"), (" ", "_"), ("?", "~q"), ("%", "~p"), ("#", "~h"), ("/", "~s"), ('"', "''"), ("&", "~a")):
            s = s.replace(a, b)
        return urllib.parse.quote(s, safe="_-~'")
    return f"https://api.memegen.link/images/{template}/{'/'.join(enc(l) for l in lines)}.png"


def twemoji(ch):
    code = "-".join(f"{ord(c):x}" for c in ch if ord(c) != 0xFE0F)
    return f"https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/72x72/{code}.png"


class Images(commands.Cog, name="Image & Meme Tools"):
    def __init__(self, bot):
        self.bot = bot
        self.session = None

    async def cog_load(self):
        os.makedirs(MEME_DIR, exist_ok=True)
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    async def fetch(self, url):
        async with self.session.get(url) as r:
            if r.status >= 400:
                raise ValueError("download failed")
            if int(r.headers.get("Content-Length") or 0) > 8_000_000:
                raise ValueError("too big")
            return await r.read()

    async def source(self, ctx, arg: str | None):
        """Image kahan se lein: attachment > reply > emoji > user > URL > author avatar."""
        if ctx.message.attachments:
            return await ctx.message.attachments[0].read()
        ref = ctx.message.reference and ctx.message.reference.resolved
        if isinstance(ref, discord.Message) and ref.attachments and not arg:
            return await ref.attachments[0].read()
        if arg:
            if m := CUSTOM_EMOJI.search(arg):
                return await self.fetch(f"https://cdn.discordapp.com/emojis/{m.group(3)}.{'gif' if m.group(1) else 'png'}")
            try:
                user = await commands.UserConverter().convert(ctx, arg)
                return await user.display_avatar.with_format("png").with_size(512).read()
            except commands.BadArgument:
                pass
            if arg.startswith("http"):
                return await self.fetch(arg)
        return await ctx.author.display_avatar.with_format("png").with_size(512).read()

    async def send_img(self, ctx, img, name="image.png"):
        buf = await asyncio.to_thread(T.to_bytes, img)
        v = ui.LayoutView(timeout=None)
        command = getattr(ctx, 'command', None)
        title = discord.utils.escape_markdown(command.qualified_name.title()) if command else 'Image'
        v.add_item(ui.Container(ui.TextDisplay(f'### {title}'), ui.Separator(),
                                ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{name}"))))
        await ctx.send(view=v, file=discord.File(buf, name), allowed_mentions=discord.AllowedMentions.none())

    async def send_url(self, ctx, url, text=None):
        v = ui.LayoutView(timeout=None)
        command = getattr(ctx, 'command', None)
        title = discord.utils.escape_markdown(command.qualified_name.title()) if command else 'Image'
        parts = [ui.TextDisplay(f'### {title}' + (f'\n{text}' if text else '')), ui.Separator(),
                 ui.MediaGallery(discord.MediaGalleryItem(media=url))]
        v.add_item(ui.Container(*parts))
        await ctx.send(view=v, allowed_mentions=discord.AllowedMentions.none())

    async def effect(self, ctx, arg, fn):
        async with ctx.typing():
            try:
                img = T.fit(T.load(await self.source(ctx, arg)))
            except Exception:
                return await ctx.send(view=error("I couldn't read that image."))
            await self.send_img(ctx, await asyncio.to_thread(fn, img))

    # ================= EMOJI TOOLS =================
    @commands.command(name="enlarge", aliases=["jumbo", "bigemoji"], extras={"perm": "None", "usage": "enlarge <emoji>"})
    async def enlarge(self, ctx, emoji: str):
        """Show an emoji in full size."""
        if m := CUSTOM_EMOJI.search(emoji):
            url = f"https://cdn.discordapp.com/emojis/{m.group(3)}.{'gif' if m.group(1) else 'png'}?size=512"
        else:
            url = twemoji(emoji)
        await self.send_url(ctx, url, f"[Download]({url})")

    @commands.command(name="steal", aliases=["addemoji", "stealemoji"], extras={"perm": "Manage Expressions", "usage": "steal <emoji|url> [name]"})
    @commands.guild_only()
    @commands.has_permissions(manage_expressions=True)
    @commands.bot_has_permissions(manage_expressions=True)
    async def steal(self, ctx, emoji: str = None, name: str = None):
        """Add an emoji from another server (or an image) to this server."""
        if m := CUSTOM_EMOJI.search(emoji or ""):
            url, name = f"https://cdn.discordapp.com/emojis/{m.group(3)}.{'gif' if m.group(1) else 'png'}", name or m.group(2)
        elif emoji and emoji.startswith("http"):
            url, name = emoji, name or "emoji"
        elif ctx.message.attachments:
            url, name = ctx.message.attachments[0].url, emoji or "emoji"
        else:
            return await show_usage(ctx)
        try:
            data = await self.fetch(url)
            e = await ctx.guild.create_custom_emoji(name=re.sub(r"\W", "", name)[:32] or "emoji", image=data, reason=f"By {ctx.author}")
        except discord.HTTPException as ex:
            return await ctx.send(view=error(f"Couldn't add the emoji: {ex.text or 'server emoji slots may be full'}"))
        except ValueError:
            return await ctx.send(view=error("Couldn't download that image."))
        await ctx.send(view=success(f"Added {e} as `:{e.name}:`"))

    @commands.command(name="rbg", aliases=["removebg"], extras={"perm": "None", "usage": "rbg [image|@user|url]"})
    async def rbg(self, ctx, *, arg: str = None):
        """Remove the background from an image."""
        if not REMOVEBG_KEY:
            return await ctx.send(view=error("`REMOVEBG_KEY` is not set in `.env` (free key: remove.bg/api)."))
        async with ctx.typing():
            try:
                data = await self.source(ctx, arg)
                form = aiohttp.FormData()
                form.add_field("image_file", data, filename="image.png")
                form.add_field("size", "auto")
                async with self.session.post("https://api.remove.bg/v1.0/removebg", data=form, headers={"X-Api-Key": REMOVEBG_KEY}) as r:
                    if r.status != 200:
                        return await ctx.send(view=error("remove.bg couldn't process that image."))
                    out = await r.read()
            except Exception:
                return await ctx.send(view=error("I couldn't read that image."))
            await self.send_img(ctx, T.load(out), "nobg.png")

    # ================= MEMES =================
    @staticmethod
    def split(text, n):
        parts = [p.strip() for p in text.split("|")]
        return (parts + [""] * n)[:n]

    @commands.command(name="drake", extras={"perm": "None", "usage": "drake <no> | <yes>"})
    async def drake(self, ctx, *, text: str):
        """Drake meme."""
        await self.send_url(ctx, memegen("drake", *self.split(text, 2)))

    @commands.command(name="changemymind", aliases=["cmm"], extras={"perm": "None", "usage": "changemymind <text>"})
    async def changemymind(self, ctx, *, text: str):
        """Change my mind meme."""
        await self.send_url(ctx, memegen("cmm", text))

    @commands.command(name="distracted", extras={"perm": "None", "usage": "distracted <new> | <guy> | <old>"})
    async def distracted(self, ctx, *, text: str):
        """Distracted boyfriend meme."""
        await self.send_url(ctx, memegen("db", *self.split(text, 3)))

    @commands.command(name="twobuttons", extras={"perm": "None", "usage": "twobuttons <button 1> | <button 2>"})
    async def twobuttons(self, ctx, *, text: str):
        """Two buttons (daily struggle) meme."""
        a, b = self.split(text, 2)
        await self.send_url(ctx, memegen("ds", a, b))

    @commands.command(name="wanted", extras={"perm": "None", "usage": "wanted [@user|image]"})
    async def wanted(self, ctx, *, arg: str = None):
        """Wanted poster."""
        await self.effect(ctx, arg, T.wanted)

    @commands.command(name="rip", extras={"perm": "None", "usage": "rip [@user]"})
    async def rip(self, ctx, user: discord.User = None):
        """RIP tombstone."""
        user = user or ctx.author
        av = T.load(await user.display_avatar.with_format("png").with_size(256).read())
        await self.send_img(ctx, await asyncio.to_thread(T.rip, av, user.display_name))

    @commands.command(name="alert", extras={"perm": "None", "usage": "alert <text>"})
    async def alert(self, ctx, *, text: str):
        """iPhone style alert."""
        await self.send_img(ctx, await asyncio.to_thread(T.alert, text[:200]))

    @commands.command(name="didyoumean", extras={"perm": "None", "usage": "didyoumean <search> | <correction>"})
    async def didyoumean(self, ctx, *, text: str):
        """Google 'did you mean' meme."""
        a, b = self.split(text, 2)
        await self.send_img(ctx, await asyncio.to_thread(T.didyoumean, a, b or a[::-1]))

    @commands.command(name="facts", extras={"perm": "None", "usage": "facts <text>"})
    async def facts(self, ctx, *, text: str):
        """Facts book meme."""
        await self.send_img(ctx, await asyncio.to_thread(T.facts, text[:250]))

    async def _base_meme(self, ctx, key, text, color, face):
        path = os.path.join(MEME_DIR, f"{key}.png")
        if os.path.exists(path):
            img = T.caption(T.load(open(path, "rb").read()), text)
        else:
            img = T.text_meme(self.split(text, 2), color, face, key)
        await self.send_img(ctx, img)

    @commands.command(name="sadcat", extras={"perm": "None", "usage": "sadcat <text>"})
    async def sadcat(self, ctx, *, text: str):
        """Sad cat meme."""
        await self._base_meme(ctx, "sadcat", text, (70, 80, 110), ":(")

    @commands.command(name="poo", extras={"perm": "None", "usage": "poo <text>"})
    async def poo(self, ctx, *, text: str):
        """Poo meme."""
        await self._base_meme(ctx, "poo", text, (120, 80, 40), "poo")

    @commands.command(name="caption", extras={"perm": "None", "usage": "caption <text> (attach image)"})
    async def caption(self, ctx, *, text: str):
        """Add a caption on top of an image."""
        async with ctx.typing():
            try:
                img = T.load(await self.source(ctx, None))
            except Exception:
                return await ctx.send(view=error("I couldn't read that image."))
            await self.send_img(ctx, await asyncio.to_thread(T.caption, img, text[:200]))

    @commands.command(name="quote", extras={"perm": "None", "usage": "quote <text> (or reply to a message)"})
    async def quote(self, ctx, *, text: str = None):
        """Turn a message into a quote card."""
        ref = ctx.message.reference and ctx.message.reference.resolved
        if isinstance(ref, discord.Message) and not text:
            author, text = ref.author, ref.content
        else:
            author = ctx.author
        if not text:
            return await show_usage(ctx)
        av = T.load(await author.display_avatar.with_format("png").with_size(512).read())
        await self.send_img(ctx, await asyncio.to_thread(T.quote_card, av, text[:300], author.display_name))

    @commands.command(name="randomquote", extras={"perm": "None"})
    async def randomquote(self, ctx):
        """Get a random inspirational quote."""
        try:
            async with self.session.get("https://zenquotes.io/api/random") as r:
                d = (await r.json(content_type=None))[0]
        except Exception:
            return await ctx.send(view=error("Couldn't fetch a quote right now."))
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"> {d['q']}\n— **{d['a']}**"), accent_colour=ACCENT))
        await ctx.send(view=v)

    # ================= EFFECTS =================
    @commands.command(name="blur", extras={"perm": "None", "usage": "blur [@user|image|url]"})
    async def blur(self, ctx, *, arg: str = None):
        """Blur an image."""
        await self.effect(ctx, arg, T.blur)

    @commands.command(name="canny", extras={"perm": "None", "usage": "canny [@user|image|url]"})
    async def canny(self, ctx, *, arg: str = None):
        """Edge-detect an image."""
        await self.effect(ctx, arg, T.canny)

    @commands.command(name="glitch", extras={"perm": "None", "usage": "glitch [@user|image|url]"})
    async def glitch(self, ctx, *, arg: str = None):
        """Glitch an image."""
        await self.effect(ctx, arg, T.glitch)

    @commands.command(name="invert", extras={"perm": "None", "usage": "invert [@user|image|url]"})
    async def invert(self, ctx, *, arg: str = None):
        """Invert an image's colours."""
        await self.effect(ctx, arg, T.invert)

    @commands.command(name="reflection", aliases=["mirror"], extras={"perm": "None", "usage": "reflection [@user|image|url]"})
    async def reflection(self, ctx, *, arg: str = None):
        """Add a reflection under an image."""
        await self.effect(ctx, arg, T.reflection)


async def setup(bot):
    await bot.add_cog(Images(bot))
