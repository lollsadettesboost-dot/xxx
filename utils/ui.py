import os
import discord
from discord import ui
from utils import emojis as E

WHITE = 0xFFFFFF
# White is the default accent throughout the bot; installations may override it.
ACCENT = int((os.getenv("ACCENT_COLOR") or "FFFFFF"), 16)
SUPPORT_URL = (os.getenv("SUPPORT_URL") or "https://discord.com")
DOCS_URL = (os.getenv("DOCS_URL") or "https://discord.com")
INVITE_URL = (os.getenv("INVITE_URL") or "https://discord.com")
VOTE_URL = (os.getenv("VOTE_URL") or "https://top.gg")


def warning_moderator(user_id):
    if isinstance(user_id, int) or (isinstance(user_id, str) and user_id.isdigit()):
        return f'<@{user_id}>'
    return discord.utils.escape_mentions(discord.utils.escape_markdown(user_id or 'Unknown'))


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


def neutral_box(*children) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(*children))
    return view


def success(text: str) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay(f"{E.TICK} · {text}"), accent_colour=0x93DA6F))
    return view


def error(text: str, *, emoji: str | None = None) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay(f"{emoji or E.CROSS} · {text}"), accent_colour=0xDC5260))
    return view


def info_view(embed: discord.Embed) -> ui.LayoutView:
    """Render a standard information card while retaining its data and links."""
    title = discord.utils.escape_markdown(embed.title or '')
    heading = f'# [{title}]({embed.url})' if title and embed.url else f'# {title}' if title else ''
    if embed.description:
        heading += f'\n{embed.description}'
    chunks = [heading[i:i + 3500] for i in range(0, len(heading), 3500)] or ['Information']
    first = ui.TextDisplay(chunks.pop(0))
    children = [ui.Section(first, accessory=ui.Thumbnail(media=embed.thumbnail.url)) if embed.thumbnail.url else first]
    children.extend(ui.TextDisplay(chunk) for chunk in chunks)
    fields = [f'**{field.name}**\n{field.value}' for field in embed.fields]
    if fields:
        children.append(sep())
        text = '\n'.join(fields)
        children.extend(ui.TextDisplay(text[i:i + 3500]) for i in range(0, len(text), 3500))
    if embed.image.url:
        children.extend((sep(), ui.MediaGallery(discord.MediaGalleryItem(media=embed.image.url))))
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(*children, accent_colour=embed.colour or ACCENT))
    return view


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
