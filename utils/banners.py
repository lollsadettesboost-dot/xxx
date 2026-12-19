"""Setup panels ke upar wale title banners (assets/banners/<name>.png).

banner('ticket') ek MediaGallery deta hai. Jab bhi koi view (send / edit) jaata hai jisme banner hai,
install() wala patch us message ke saath image apne aap attach kar deta hai - cogs mein kuch extra nahi karna.
"""
import os
import discord
from discord import ui
from discord.ext import commands

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "banners")


def _fname(name: str) -> str:
    return f"banner_{name}.png"


def banner(name: str):
    """Container ke andar lagane ke liye. File na ho to purane jaisa spaced text de deta hai."""
    if not os.path.exists(os.path.join(DIR, f"{name}.png")):
        from utils.ui import spaced
        return ui.TextDisplay(f"# {spaced(name)}")
    g = ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{_fname(name)}"))
    g.banner_name = name
    return g


def _names(view) -> list:
    out = []

    def walk(items):
        for it in items:
            n = getattr(it, "banner_name", None)
            if n and n not in out:
                out.append(n)
            kids = getattr(it, "children", None)
            if kids:
                walk(kids)
    walk(getattr(view, "children", []) or [])
    return out


def _files(view):
    return [discord.File(os.path.join(DIR, f"{n}.png"), filename=_fname(n)) for n in _names(view)]


def install():
    """main.py mein ek baar chalao (bot banne se pehle)."""
    MISSING = discord.utils.MISSING

    orig_send = discord.abc.Messageable.send

    async def send(self, *a, **kw):
        v = kw.get("view")
        if v is not None and not kw.get("files") and not kw.get("file"):
            f = _files(v)
            if f:
                kw["files"] = f
        return await orig_send(self, *a, **kw)
    discord.abc.Messageable.send = send

    orig_sm = discord.InteractionResponse.send_message

    async def send_message(self, *a, **kw):
        v = kw.get("view")
        if v is not None and not kw.get("files") and not kw.get("file"):
            f = _files(v)
            if f:
                kw["files"] = f
        return await orig_sm(self, *a, **kw)
    discord.InteractionResponse.send_message = send_message

    orig_em = discord.InteractionResponse.edit_message

    async def edit_message(self, *a, **kw):
        v = kw.get("view")
        if v is not None and kw.get("attachments", MISSING) is MISSING:
            names = _names(v)
            msg = getattr(self._parent, "message", None)
            have = {x.filename for x in (msg.attachments if msg else [])}
            if names and not all(_fname(n) in have for n in names):
                kw["attachments"] = _files(v)
        return await orig_em(self, *a, **kw)
    discord.InteractionResponse.edit_message = edit_message

    orig_edit = discord.Message.edit

    async def edit(self, *a, **kw):
        v = kw.get("view")
        if v is not None and kw.get("attachments", MISSING) is MISSING:
            names = _names(v)
            have = {x.filename for x in self.attachments}
            if names and not all(_fname(n) in have for n in names):
                kw["attachments"] = _files(v)
        return await orig_edit(self, *a, **kw)
    discord.Message.edit = edit
