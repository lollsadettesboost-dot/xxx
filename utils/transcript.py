import html
import io
import discord

CSS = """body{background:#313338;color:#dbdee1;font-family:Whitney,'Segoe UI',Arial,sans-serif;margin:0;padding:20px}
.h{background:#2b2d31;border-radius:8px;padding:16px;margin-bottom:16px}.h h1{margin:0 0 6px;font-size:20px;color:#fff}
.m{display:flex;gap:12px;padding:6px 0}.a{width:40px;height:40px;border-radius:50%;flex:none}
.n{font-weight:600;color:#fff}.t{color:#949ba4;font-size:12px;margin-left:6px}.c{white-space:pre-wrap;word-wrap:break-word}
.e{border-left:4px solid #4e5058;background:#2b2d31;border-radius:4px;padding:8px 12px;margin-top:4px}
a{color:#00a8fc}.bot{background:#5865f2;color:#fff;font-size:10px;padding:1px 4px;border-radius:3px;margin-left:4px}"""


async def build(channel: discord.TextChannel, title: str, info: str) -> discord.File:
    parts = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{CSS}</style></head><body>",
             f"<div class='h'><h1>{html.escape(title)}</h1><div>{html.escape(info)}</div></div>"]
    async for m in channel.history(limit=None, oldest_first=True):
        body = html.escape(m.content or "")
        for e in m.embeds:
            body += f"<div class='e'><b>{html.escape(e.title or '')}</b><br>{html.escape(e.description or '')}</div>"
        for comp in m.components:  # V2 text bhi transcript mein aaye
            txt = getattr(comp, "content", None)
            if txt:
                body += f"<div class='e'>{html.escape(txt)}</div>"
            for ch in getattr(comp, "children", []) or []:
                t2 = getattr(ch, "content", None)
                if t2:
                    body += f"<div class='e'>{html.escape(t2)}</div>"
        for a in m.attachments:
            body += f"<div><a href='{html.escape(a.url)}'>{html.escape(a.filename)}</a></div>"
        bot = "<span class='bot'>APP</span>" if m.author.bot else ""
        parts.append(f"<div class='m'><img class='a' src='{m.author.display_avatar.url}'><div><span class='n'>{html.escape(m.author.display_name)}</span>{bot}"
                     f"<span class='t'>{m.created_at.strftime('%d/%m/%Y %H:%M')}</span><div class='c'>{body}</div></div></div>")
    parts.append("</body></html>")
    return io.BytesIO("".join(parts).encode())
