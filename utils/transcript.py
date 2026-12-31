import html
import tempfile
from typing import BinaryIO
import discord

CSS = """body{background:#313338;color:#dbdee1;font-family:Whitney,'Segoe UI',Arial,sans-serif;margin:0;padding:20px}
.h{background:#2b2d31;border-radius:8px;padding:16px;margin-bottom:16px}.h h1{margin:0 0 6px;font-size:20px;color:#fff}
.m{display:flex;gap:12px;padding:6px 0}.a{width:40px;height:40px;border-radius:50%;flex:none}
.n{font-weight:600;color:#fff}.t{color:#949ba4;font-size:12px;margin-left:6px}.c{white-space:pre-wrap;word-wrap:break-word}
.e{border-left:4px solid #4e5058;background:#2b2d31;border-radius:4px;padding:8px 12px;margin-top:4px}
a{color:#00a8fc}.bot{background:#5865f2;color:#fff;font-size:10px;padding:1px 4px;border-radius:3px;margin-left:4px}"""


def component_text(component):
    """Yield text from nested Discord components without assuming a fixed depth."""
    content = getattr(component, 'content', None)
    if isinstance(content, str) and content:
        yield content
    for child in getattr(component, 'children', ()) or ():
        yield from component_text(child)
    accessory = getattr(component, 'accessory', None)
    if accessory is not None:
        yield from component_text(accessory)


async def build(channel: discord.TextChannel, title: str, info: str) -> BinaryIO:
    # Leave the source ticket available if the transcript cannot be uploaded intact.
    maximum = getattr(channel.guild, 'filesize_limit', 8_000_000) or 8_000_000
    output = tempfile.SpooledTemporaryFile(max_size=1_000_000, mode='w+b')
    size = 0

    def write(value):
        nonlocal size
        data = value.encode('utf-8')
        size += len(data)
        if size > maximum:
            raise ValueError('The ticket transcript exceeds the server upload limit.')
        output.write(data)

    try:
        write(f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{CSS}</style></head><body>")
        write(f"<div class='h'><h1>{html.escape(title)}</h1><div>{html.escape(info)}</div></div>")
        async for m in channel.history(limit=None, oldest_first=True):
            body = html.escape(m.content or '')
            for e in m.embeds:
                body += f"<div class='e'><b>{html.escape(e.title or '')}</b><br>{html.escape(e.description or '')}"
                for field in e.fields:
                    body += f"<div><b>{html.escape(field.name or '')}</b><br>{html.escape(field.value or '')}</div>"
                footer = getattr(e.footer, 'text', None)
                if footer:
                    body += f"<div>{html.escape(footer)}</div>"
                body += '</div>'
            for comp in m.components:
                for value in component_text(comp):
                    body += f"<div class='e'>{html.escape(value)}</div>"
            for a in m.attachments:
                body += f"<div><a href='{html.escape(a.url, quote=True)}'>{html.escape(a.filename)}</a> <small>(not stored in this transcript; Discord link may expire)</small></div>"
            for sticker in getattr(m, 'stickers', ()):
                body += f"<div>Sticker: {html.escape(sticker.name)}</div>"
            if getattr(m, 'edited_at', None):
                body += "<div><small>Edited</small></div>"
            reference = getattr(m, 'reference', None)
            if reference and reference.message_id:
                body += f"<div><small>Reply to message {html.escape(str(reference.message_id))}</small></div>"
            bot = "<span class='bot'>APP</span>" if m.author.bot else ''
            write(f"<div class='m'><img class='a' src='{html.escape(str(m.author.display_avatar.url), quote=True)}'><div><span class='n'>{html.escape(m.author.display_name)}</span>{bot}"
                  f"<span class='t'>{m.created_at.strftime('%d/%m/%Y %H:%M')}</span><div class='c'>{body}</div></div></div>")
        write('</body></html>')
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise
