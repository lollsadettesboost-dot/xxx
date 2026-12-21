import discord
from discord.ext import commands
from cogs.help import show_usage
from discord import ui
from utils.ui import success, error, box
from utils import emojis as E


class Owner(commands.Cog):
    """Compatibility commands for the retired Premium system."""
    def __init__(self, bot):
        self.bot = bot

    @commands.group(name="premium", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def premium(self, ctx):
        """Explain that the bot no longer requires Premium."""
        await self.premium_retired(ctx)

    async def premium_retired(self, ctx):
        await ctx.send(view=box(ui.TextDisplay("### Premium\nBot features no longer require a Premium subscription.")))

    @premium.command(name="add", hidden=True, extras={"usage": "premium add <guild_id> [days]"})
    async def premium_add(self, ctx, guild_id: int, days: int = 0):
        """Explain that server Premium grants are no longer needed."""
        await self.premium_retired(ctx)

    @premium.command(name="remove", hidden=True, extras={"usage": "premium remove <guild_id>"})
    async def premium_remove(self, ctx, guild_id: int):
        """Explain that server Premium grants are no longer used."""
        await self.premium_retired(ctx)

    @premium.command(name="grant", hidden=True, extras={"usage": "premium grant <user> <plan>"})
    async def premium_grant_user(self, ctx, user: discord.User, plan: str):
        """Explain that credit plans are no longer needed."""
        await self.premium_retired(ctx)

    @premium.command(name="revoke", hidden=True, extras={"usage": "premium revoke <user>"})
    async def premium_revoke_user(self, ctx, user: discord.User):
        """Explain that credit plans are no longer used."""
        await self.premium_retired(ctx)

    @premium.command(name="status", extras={"usage": "premium status [user]"})
    async def premium_user_status(self, ctx, user: discord.User = None):
        """Explain that credit plans are no longer needed."""
        await self.premium_retired(ctx)


async def setup(bot):
    await bot.add_cog(Owner(bot))
    await setup_emoji_tools(bot)


# ================= Custom emoji manager (bot owner only) =================
import asyncio as _asyncio
import hashlib as _hashlib
import io as _io
import json as _json
import os as _os
import re as _re
import tempfile as _tempfile
import discord as _discord
from PIL import Image as _Image, ImageChops as _ImageChops, ImageStat as _ImageStat

EMOJI_DIR = "emoji_images"


class EmojiRenameError(Exception):
    pass


class EmojiTools(commands.Cog):
    """Bot ke application emojis upload karo aur slots se jodo (utils/emojis.py ke constants badal jaate hain)."""

    def __init__(self, bot):
        self.bot = bot
        self._sync_lock = _asyncio.Lock()
        self._ui_sync_attempted = False

    def _load(self, *, strict=False):
        try:
            with open("data/emojis.json") as file:
                data = _json.load(file)
            if not isinstance(data, dict):
                raise ValueError("emoji references must be an object")
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as ex:
            if strict:
                raise EmojiRenameError(f"cannot read saved emoji references: {ex}") from ex
            return {}

    def _save(self, d):
        _os.makedirs("data", exist_ok=True)
        path = None
        try:
            with _tempfile.NamedTemporaryFile(mode="w", dir="data", delete=False) as file:
                path = file.name
                _json.dump(d, file, indent=1)
            _os.replace(path, "data/emojis.json")
        finally:
            if path and _os.path.exists(path):
                _os.unlink(path)

    @staticmethod
    def _white_slots():
        """Packaged emoji that have a recolored version."""
        try:
            with open(_os.path.join(EMOJI_DIR, "white-slots.json")) as file:
                values = _json.load(file)
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise ValueError("expected a list of slots")
            return set(values) & set(E.all_slots())
        except FileNotFoundError:
            return set()
        except (OSError, ValueError) as ex:
            raise EmojiRenameError(f"cannot read white emoji manifest: {ex}") from ex

    @staticmethod
    def _white_name(slot):
        name = f"liability_w_{slot}"
        if len(name) > 32:
            raise EmojiRenameError(f"white emoji name too long: {slot}")
        return name

    async def sync_white_slots(self):
        """Point recolored slots at white application emojis without deleting old ones."""
        async with self._sync_lock:
            slots = self._white_slots()
            saved = self._load(strict=True)
            live = await self.bot.fetch_application_emojis()
            by_name = {}
            for emoji in live:
                by_name.setdefault(emoji.name.casefold(), []).append(emoji)
            uploaded, failed = 0, []
            for slot in sorted(slots):
                name = self._white_name(slot)
                matches = by_name.get(name.casefold(), [])
                if len(matches) > 1:
                    failed.append(f"{slot}: ambiguous name")
                    continue
                if matches:
                    emoji = matches[0]
                else:
                    try:
                        with open(_os.path.join(EMOJI_DIR, f"{slot}.png"), "rb") as file:
                            data = file.read()
                        emoji = await self.bot.create_application_emoji(name=name, image=data)
                    except (OSError, _discord.HTTPException):
                        failed.append(f"{slot}: upload failed")
                        continue
                    by_name[name.casefold()] = [emoji]
                    uploaded += 1
                # Save each slot after upload so an interruption cannot orphan all progress.
                saved[slot] = str(emoji)
                self._save(saved)
                E.reload()
            return uploaded, failed

    async def _existing(self):
        """Fetch application emojis and reconcile saved references by ID."""
        saved = self._load(strict=True)
        emojis = await self.bot.fetch_application_emojis()
        # Reconcile saved references with the current application emoji IDs.
        by_id = {str(emoji.id): emoji for emoji in emojis if emoji.name.startswith("liability")}
        changed = False
        for slot, value in saved.items():
            match = _re.fullmatch(r"<a?:[^:]+:(\d+)>", value) if isinstance(value, str) else None
            if match and match.group(1) in by_id:
                current = str(by_id[match.group(1)])
                if value != current:
                    saved[slot] = current
                    changed = True
        # Rebuild missing slot references from the existing application emojis.
        # Ambiguous names are left alone rather than choosing a different image.
        white_slots = self._white_slots()
        for slot in E.all_slots():
            if slot in saved:
                continue
            name = self._white_name(slot) if slot in white_slots else f"liability_{slot}"[:32]
            matches = [emoji for emoji in emojis if emoji.name.lower() == name]
            if not matches and slot in white_slots:
                name = f"liability_{slot}"[:32]
                matches = [emoji for emoji in emojis if emoji.name.lower() == name]
            if len(matches) == 1:
                saved[slot] = str(matches[0])
                changed = True
        if changed:
            self._save(saved)
            E.reload()
        return {e.name: e for e in emojis}

    @staticmethod
    def _same_image(first: bytes, second: bytes) -> bool:
        # Discord may resize an uploaded emoji. Compare the visible pixels after
        # normalizing both images, allowing for minor resampling differences.
        images = []
        for data in (first, second):
            with _Image.open(_io.BytesIO(data)) as image:
                rgba = image.convert("RGBA").resize((32, 32), _Image.Resampling.LANCZOS)
            background = _Image.new("RGBA", rgba.size, "white")
            images.append(_Image.alpha_composite(background, rgba).convert("RGB"))
        return max(_ImageStat.Stat(_ImageChops.difference(*images)).mean) <= 3

    def _save_help_state(self, emoji_id, digest):
        _os.makedirs("data", exist_ok=True)
        with open("data/help-image.json", "w") as file:
            _json.dump({"id": emoji_id, "sha256": digest}, file)

    async def _refresh_help(self, existing):
        """Install the requested help image without touching other emoji slots."""
        path = _os.path.join(EMOJI_DIR, "help.png")
        if not _os.path.isfile(path):
            return
        with open(path, "rb") as file:
            image = file.read()
        digest = _hashlib.sha256(image).hexdigest()
        state_path = "data/help-image.json"
        try:
            with open(state_path) as file:
                state = _json.load(file)
        except (OSError, ValueError):
            state = {}
        old = existing.get("liability_help")
        temporary_name = f"liability_help_{digest[:12]}"
        temporary = existing.get(temporary_name)
        saved = self._load(strict=True)

        if old and state == {"id": old.id, "sha256": digest}:
            return
        if old and not temporary and self._same_image(await old.read(), image):
            updated = old
        else:
            if temporary:
                if not self._same_image(await temporary.read(), image):
                    raise EmojiRenameError("help image update name is already in use")
                updated = temporary
            else:
                updated = await self.bot.create_application_emoji(name=temporary_name, image=image)
            # Save the new ID before deleting the old emoji, so a failure can be retried.
            saved["help"] = str(updated)
            self._save(saved)
            E.reload()
            if old:
                await old.delete()
            updated = await updated.edit(name="liability_help")
        saved["help"] = str(updated)
        self._save(saved)
        E.reload()
        self._save_help_state(updated.id, digest)

    async def _upload(self, slot: str, data: bytes, existing: dict | None = None):
        name = f"liability_{slot}"[:32]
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
            async with self._sync_lock:
                e = await self._upload(slot, await ctx.message.attachments[0].read())
                d = self._load()
                d[slot] = str(e)
                self._save(d)
                E.reload()
                if slot == "help" and _os.path.isfile(_os.path.join(EMOJI_DIR, "help.png")):
                    with open(_os.path.join(EMOJI_DIR, "help.png"), "rb") as file:
                        self._save_help_state(e.id, _hashlib.sha256(file.read()).hexdigest())
        except _discord.HTTPException as ex:
            return await ctx.send(view=error(f"Upload failed: {ex.text}"))
        except EmojiRenameError as ex:
            return await ctx.send(view=error(f"Emoji rename failed: {ex}"))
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
            except EmojiRenameError as ex:
                return 0, [f"rename: {ex}"]
            d = self._load()
            white_slots = self._white_slots()
            sem, done = _asyncio.Semaphore(4), 0

            async def one(slot, fn):
                nonlocal done
                name = f"liability_{slot}"[:32]
                if not force and slot in d and (slot in E.UI_SLOTS or
                                                   (slot in white_slots and d[slot].startswith(
                                                       (f"<:{self._white_name(slot)}:", f"<a:{self._white_name(slot)}:")))):
                    return  # Keep interface overrides and recolored references.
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

    async def sync_ui_slots(self):
        """Install missing interface slots without replacing saved or existing emoji."""
        async with self._sync_lock:
            saved = self._load(strict=True)
            live = await self.bot.fetch_application_emojis()
            by_name = {}
            for emoji in live:
                by_name.setdefault(emoji.name.casefold(), []).append(emoji)
            uploaded, failed = 0, []
            for slot in E.UI_SLOTS:
                if slot in saved:
                    continue
                path = _os.path.join(EMOJI_DIR, f"{slot}.png")
                if not _os.path.isfile(path):
                    continue
                name = f"liability_{slot}"
                matches = by_name.get(name.casefold(), [])
                if len(matches) > 1:
                    failed.append(f"{slot}: ambiguous name")
                    continue
                if matches:
                    emoji = matches[0]
                else:
                    try:
                        with open(path, "rb") as file:
                            image = file.read()
                        emoji = await self.bot.create_application_emoji(name=name, image=image)
                    except (OSError, _discord.HTTPException):
                        failed.append(f"{slot}: upload failed")
                        continue
                    by_name[name.casefold()] = [emoji]
                    uploaded += 1
                saved[slot] = str(emoji)
                self._save(saved)
                E.reload()
            return uploaded, failed

    @emojis.command(name="renameprefix", extras={"perm": "Bot Owner", "usage": "emojis renameprefix <old_prefix>"})
    @commands.is_owner()
    async def emojis_renameprefix(self, ctx, old_prefix: str):
        """Rename application emojis with a chosen prefix, preserving their IDs."""
        if not old_prefix or "liability".startswith(old_prefix.casefold()):
            return await show_usage(ctx)
        async with self._sync_lock:
            try:
                saved = self._load(strict=True)
                emojis = await self.bot.fetch_application_emojis()
            except _discord.HTTPException as ex:
                return await ctx.send(view=error(f"Unable to fetch emojis: {ex.text}"))
            except EmojiRenameError as ex:
                return await ctx.send(view=error(str(ex)))
            occupied = {emoji.name.casefold(): emoji.id for emoji in emojis}
            renamed, failed = {}, []
            for emoji in emojis:
                if not emoji.name.casefold().startswith(old_prefix.casefold()):
                    continue
                name = "liability" + emoji.name[len(old_prefix):]
                if len(name) > 32 or (name.casefold() in occupied and occupied[name.casefold()] != emoji.id):
                    failed.append(emoji.name)
                    continue
                try:
                    updated = await emoji.edit(name=name)
                    occupied[name.casefold()] = emoji.id
                    renamed[str(emoji.id)] = updated
                except _discord.HTTPException:
                    failed.append(emoji.name)
            changed = False
            for slot, value in saved.items():
                match = _re.fullmatch(r"<a?:[^:]+:(\d+)>", value) if isinstance(value, str) else None
                if match and match.group(1) in renamed:
                    saved[slot] = str(renamed[match.group(1)])
                    changed = True
            if changed:
                self._save(saved)
                E.reload()
        result = f"Renamed **{len(renamed)}** emojis."
        if failed:
            result += "\nCould not rename: " + ", ".join(failed[:6])
        await ctx.send(view=success(result))

    @emojis.command(name="sync")
    @commands.is_owner()
    async def emojis_sync(self, ctx, mode: str = ""):
        """emoji_images/ ki nayi files upload karo (naam = slot naam). `emojis sync force` se sab dobara upload."""
        async with ctx.typing():
            if mode.lower() == "force":
                done, bad = await self.sync_folder(force=True)
            else:
                done, bad = await self.sync_white_slots()
                other_count, other_bad = await self.sync_folder()
                done += other_count
                bad.extend(other_bad)
        await ctx.send(view=success(f"Uploaded **{done}** emojis." + ("\n**Failed:** " + ", ".join(bad[:6]) if bad else "")))

    @commands.Cog.listener()
    async def on_ready(self):
        """Pehli baar start par (data/emojis.json na ho) emoji_images apne aap upload ho jaate hain."""
        try:
            async with self._sync_lock:
                existing = await self._existing()
                had_saved_map = _os.path.exists("data/emojis.json")
                # White assets use a new ID; preserve earlier messages and old images.
                if "help" not in self._white_slots():
                    await self._refresh_help(existing)
        except (_discord.HTTPException, OSError) as ex:
            print(f"[emojis] rename fetch failed: {ex}")
            return
        except EmojiRenameError as ex:
            print(f"[emojis] rename failed: {ex}")
            return
        if _os.getenv("AUTO_SYNC_EMOJIS", "true").lower() != "true":
            return
        if not self._ui_sync_attempted:
            self._ui_sync_attempted = True
            try:
                white_count, white_failed = await self.sync_white_slots()
                if white_count or white_failed:
                    print(f"[emojis] white sync: {white_count} uploaded" +
                          (f", failed: {white_failed}" if white_failed else ""))
                count, failed = await self.sync_ui_slots()
                if count or failed:
                    print(f"[emojis] interface sync: {count} uploaded" + (f", failed: {failed}" if failed else ""))
            except (_discord.HTTPException, OSError, EmojiRenameError) as ex:
                print(f"[emojis] interface sync failed: {type(ex).__name__}")
        if had_saved_map:
            return
        known_names = {f"liability_{slot}"[:32] for slot in E.all_slots()}
        if any(name.lower() in known_names for name in existing):
            print("[emojis] ambiguous existing emoji names; automatic sync skipped")
            return
        done, bad = await self.sync_folder(only=set(E.all_slots()) - set(E.UI_SLOTS))
        print(f"[emojis] auto-sync: {done} uploaded" + (f", failed: {bad[:3]}" if bad else ""))


async def setup_emoji_tools(bot):
    await bot.add_cog(EmojiTools(bot))
