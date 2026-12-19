import time
from discord.ext import commands
from cogs.help import show_usage
from utils import db
from discord import ui
from utils.ui import success, error, box, link_row, PREMIUM_URL
from utils.checks import guild_has_premium
from utils import emojis as E


class Owner(commands.Cog):
    """Bot owner only: premium dena/hatana."""
    def __init__(self, bot):
        self.bot = bot

    @commands.group(name="premium", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def premium(self, ctx):
        """Check this server's premium status."""
        if not await self.bot.is_owner(ctx.author):
            has = ctx.guild and await guild_has_premium(ctx.guild.id)
            text = f"{E.PREMIUM} This server has **Premium** active." if has else "This server does not have Premium."
            return await ctx.send(view=box(ui.TextDisplay(f"### Premium\n{text}"), link_row(("Premium", PREMIUM_URL, E.PREMIUM))))
        rows = await db.fetchall("SELECT guild_id, expires FROM premium")
        await ctx.send(view=success("\n".join(f"`{g}` — {'lifetime' if e == 0 else f'<t:{e}:R>'}" for g, e in rows) or "No premium servers."))

    @premium.command(name="add", extras={"perm": "Bot Owner", "usage": "premium add <guild_id> [days]"})
    @commands.is_owner()
    async def premium_add(self, ctx, guild_id: int, days: int = 0):
        """days=0 means lifetime"""
        exp = 0 if days == 0 else int(time.time() + days * 86400)
        await db.execute("INSERT OR REPLACE INTO premium VALUES (?, ?)", guild_id, exp)
        await ctx.send(view=success(f"Premium added for `{guild_id}`."))

    @premium.command(name="remove", extras={"perm": "Bot Owner", "usage": "premium remove <guild_id>"})
    @commands.is_owner()
    async def premium_remove(self, ctx, guild_id: int):
        """Remove premium from a server."""
        await db.execute("DELETE FROM premium WHERE guild_id=?", guild_id)
        await ctx.send(view=success(f"Premium removed for `{guild_id}`."))


async def setup(bot):
    await bot.add_cog(Owner(bot))
    await setup_emoji_tools(bot)


# ================= Custom emoji manager (bot owner only) =================
import asyncio as _asyncio
import json as _json
import os as _os
import re as _re
import discord as _discord

EMOJI_DIR = "emoji_images"
EMOJI_PREFIX = _re.sub(r"\W", "", _os.getenv("EMOJI_PREFIX") or "ic") or "ic"  # nome su Discord: <prefisso>_<slot>


def emoji_name(slot: str) -> str:
    return f"{EMOJI_PREFIX}_{slot}"[:32]


class EmojiTools(commands.Cog):
    """Bot ke application emojis upload karo aur slots se jodo (utils/emojis.py ke constants badal jaate hain)."""

    def __init__(self, bot):
        self.bot = bot
        self._sync_lock = _asyncio.Lock()

    def _load(self):
        try:
            return _json.load(open("data/emojis.json"))
        except (OSError, ValueError):
            return {}

    def _save(self, d):
        _os.makedirs("data", exist_ok=True)
        _json.dump(d, open("data/emojis.json", "w"), indent=1)

    async def _existing(self):
        """Bot ke saare application emojis EK baar fetch karo (pehle har emoji ke liye alag fetch hota tha - wahi slow tha)."""
        return {e.name: e for e in await self.bot.fetch_application_emojis()}

    async def _upload(self, slot: str, data: bytes, existing: dict | None = None):
        name = emoji_name(slot)
        if existing is None:
            existing = await self._existing()
        if old := existing.get(name):
            await old.delete()  # purana hatao, naya daalo (update)
        e = await self.bot.create_application_emoji(name=name, image=data)
        existing[name] = e
        return e

    @commands.group(name="emojis", hidden=True, invoke_without_command=True, extras={"perm": "Bot Owner"}, case_insensitive=True)
    @commands.is_owner()
    async def emojis(self, ctx):
        """Emoji manager: sync / add / list / reload / slots"""
        await ctx.invoke(self.bot.get_command("help"), command="emojis")

    @emojis.command(name="slots")
    @commands.is_owner()
    async def emojis_slots(self, ctx):
        """Saare slot naam dikhao."""
        from utils import emojis as E
        slots = E.all_slots()
        await ctx.send(view=box(ui.TextDisplay("### Emoji slots\n" + ", ".join(f"`{s}`" for s in slots)[:3800])))

    @emojis.command(name="list")
    @commands.is_owner()
    async def emojis_list(self, ctx):
        """Kaun se slot custom emoji se jude hain."""
        d = self._load()
        body = "\n".join(f"`{k}` {v}" for k, v in sorted(d.items())) or "Abhi koi custom emoji set nahi hai."
        await ctx.send(view=box(ui.TextDisplay(f"### Custom emojis [{len(d)}]\n{body[:3700]}")))

    @emojis.command(name="reload")
    @commands.is_owner()
    async def emojis_reload(self, ctx):
        """data/emojis.json dobara padho."""
        from utils import emojis as E
        await ctx.send(view=success(f"Reloaded **{E.reload()}** emojis."))

    @emojis.command(name="add", extras={"perm": "Bot Owner", "usage": "emojis add <slot> (image attach karo)"})
    @commands.is_owner()
    async def emojis_add(self, ctx, slot: str):
        """Ek image ko slot ke emoji ke roop mein upload karo."""
        from utils import emojis as E
        slot = slot.lower()
        if slot not in E.all_slots():
            return await show_usage(ctx)
        if not ctx.message.attachments:
            return await show_usage(ctx)
        try:
            e = await self._upload(slot, await ctx.message.attachments[0].read())
        except _discord.HTTPException as ex:
            return await ctx.send(view=error(f"Upload failed: {ex.text}"))
        d = self._load()
        d[slot] = str(e)
        self._save(d)
        E.reload()
        await ctx.send(view=success(f"`{slot}` ab {e} hai."))

    async def sync_folder(self, only=None, force=False):
        """emoji_images/ ki files (naam = slot naam) bot ke application emojis mein daalo. Returns (done, failed).
        only = sirf yeh slots (jaldi kaam ke liye), force = jo pehle se upload hain unhe bhi dobara daalo.
        Pehle se upload emojis skip hote hain, aur baaki 4-4 ek saath upload hote hain."""
        from utils import emojis as E
        if not _os.path.isdir(EMOJI_DIR):
            return 0, ["folder nahi mila"]
        async with self._sync_lock:
            slots, bad = set(E.all_slots()), []
            d = {k: v for k, v in self._load().items() if k in slots}  # slot con vecchi nomi vengono scartati
            todo = []
            for fn in sorted(_os.listdir(EMOJI_DIR)):
                slot, ext = _os.path.splitext(fn)
                slot = slot.lower()
                if ext.lower() not in (".png", ".webp", ".gif", ".jpg") or slot not in slots or (only is not None and slot not in only):
                    continue
                todo.append((slot, fn))
            try:
                existing = await self._existing()
            except _discord.HTTPException as ex:
                return 0, [f"fetch: {(ex.text or '')[:40]}"]
            sem, done = _asyncio.Semaphore(4), 0

            async def one(slot, fn):
                nonlocal done
                name = emoji_name(slot)
                if not force and name in existing:
                    d[slot] = str(existing[name])  # pehle se hai - bas json mein jod do
                    return
                async with sem:
                    try:
                        with open(_os.path.join(EMOJI_DIR, fn), "rb") as fh:
                            data = fh.read()
                        d[slot] = str(await self._upload(slot, data, existing))
                        done += 1
                    except _discord.HTTPException as ex:
                        bad.append(f"{fn}: {(ex.text or '')[:40]}")
            await _asyncio.gather(*(one(sl, fn) for sl, fn in todo))
            self._save(d)
            E.reload()
            return done, bad

    @emojis.command(name="sync")
    @commands.is_owner()
    async def emojis_sync(self, ctx, mode: str = ""):
        """emoji_images/ ki nayi files upload karo (naam = slot naam). `emojis sync force` se sab dobara upload."""
        async with ctx.typing():
            done, bad = await self.sync_folder(force=mode.lower() == "force")
        await ctx.send(view=success(f"Uploaded **{done}** emojis." + (f"\n**Failed:** " + ", ".join(bad[:6]) if bad else "")))

    @commands.Cog.listener()
    async def on_ready(self):
        """All'avvio carica da solo le immagini di emoji_images/ che non sono ancora registrate in data/emojis.json."""
        if _os.getenv("AUTO_SYNC_EMOJIS", "true").lower() != "true" or not _os.path.isdir(EMOJI_DIR):
            return
        from utils import emojis as E
        slots, saved = set(E.all_slots()), self._load()
        pending = [fn for fn in _os.listdir(EMOJI_DIR)
                   if _os.path.splitext(fn)[1].lower() in (".png", ".webp", ".gif", ".jpg")
                   and _os.path.splitext(fn)[0].lower() in slots and _os.path.splitext(fn)[0].lower() not in saved]
        if not pending:
            return
        done, bad = await self.sync_folder()
        print(f"[emojis] auto-sync: {done} uploaded" + (f", failed: {bad[:3]}" if bad else ""))


async def setup_emoji_tools(bot):
    await bot.add_cog(EmojiTools(bot))
