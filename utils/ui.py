import os
import discord
from discord import ui
from utils import emojis as E

WHITE = 0xFFFFFF
# Original ke help panel ki side wali patti ka colour (screenshot se liya)
ACCENT = int((os.getenv("ACCENT_COLOR") or "484852"), 16)
SUPPORT_URL = (os.getenv("SUPPORT_URL") or "https://discord.com")
DOCS_URL = (os.getenv("DOCS_URL") or "https://discord.com")
INVITE_URL = (os.getenv("INVITE_URL") or "https://discord.com")
VOTE_URL = (os.getenv("VOTE_URL") or "https://top.gg")
PREMIUM_URL = (os.getenv("PREMIUM_URL") or "https://discord.com")


def sep(visible=True):
    return ui.Separator(visible=visible, spacing=discord.SeparatorSpacing.small)


def link_row(*buttons):
    row = ui.ActionRow()
    for label, url, emoji in buttons:
        row.add_item(ui.Button(label=label, url=url, emoji=emoji, style=discord.ButtonStyle.link))
    return row


def box(*children) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(*children, accent_colour=ACCENT))
    return view


def success(text: str) -> ui.LayoutView:
    return box(ui.TextDisplay(f"{E.TICK} | {text}"))


def error(text: str) -> ui.LayoutView:
    return box(ui.TextDisplay(f"{E.CROSS} | {text}"))


def premium_required() -> ui.LayoutView:
    return box(
        ui.TextDisplay("**Premium Required**\nTo use this command, please support the bot\nby voting on **top.gg** or buy **premium**"),
        link_row(("Vote Now", VOTE_URL, E.VOTE), ("Premium", PREMIUM_URL, E.PREMIUM)),
    )


def spaced(title: str) -> str:
    """'FEEDBACK' -> spaced heading. Lamba title ho to gap apne aap kam hota hai taaki letters neeche wrap na hon."""
    t = title.upper()
    n = len(t)
    if n <= 8:
        sep, lead = "\u2002\u2004", "\u2800\u2004"
    elif n <= 10:
        sep, lead = "\u2002", "\u2800"
    else:
        sep, lead = "\u2009", ""
    return lead + sep.join(t)


def qembed(text: str, guild=None, color: int = WHITE) -> discord.Embed:
    """Original ka simple message: white stripe + quote text (guild ho to upar server ka naam/icon)."""
    e = discord.Embed(color=color, description="\n".join(f"> {l}" if l else ">" for l in text.split("\n")))
    if guild:
        e.set_author(name=guild.name, icon_url=guild.icon.url if guild.icon else None)
    return e


def not_configured_view(title: str, text: str, hint: str, color: int = 0xED4245) -> ui.LayoutView:
    """Red accent 'Not Configured' card (voicemaster reset jaisa)."""
    r = ui.ActionRow()
    r.add_item(ui.Button(label=hint, disabled=True, style=discord.ButtonStyle.secondary, custom_id="nc:hint"))
    v = ui.LayoutView(timeout=None)
    v.add_item(ui.Container(ui.TextDisplay(f"## {title}\n> **Not Configured**\n> {text}"), r, accent_colour=color))
    return v


def status_view(title: str, lines: str, color: int = 0x57F287) -> ui.LayoutView:
    """Green accent 'Enabled' card: title, text, line, hint."""
    v = ui.LayoutView(timeout=None)
    v.add_item(ui.Container(ui.TextDisplay(f"### {title}\n{lines}"), accent_colour=color))
    return v
