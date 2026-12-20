"""Opt-in social embeds coordinated with the moderation pipeline."""
import asyncio
import html
import io
import re
from collections import OrderedDict
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.public_fetch import fetch_public, validate_url
from utils.ui import ACCENT, box, error, success

SOCIAL = re.compile(r'https?://(?:(?:(?:www\.|m\.)?tiktok\.com/(?:@[^\s/]{1,100}/video/\d{1,30}|t/\w{1,100}|v/\d{1,30}))|'
                    r'(?:(?:vm|vt)\.tiktok\.com/\w{1,100})|(?:(?:www\.)?(?:twitter|x)\.com/\w{1,100}/status/\d{1,30})|'
                    r'(?:(?:www\.)?instagram\.com/(?:p|reel|tv)/[\w-]{1,100}))', re.I)


class OpenGraph(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}
    def handle_starttag(self, tag, attrs):
        if tag.lower() == 'meta':
            attrs = dict(attrs)
            key = attrs.get('property') or attrs.get('name')
            if key and key.startswith('og:'):
                self.values[key[3:]] = attrs.get('content', '')


def https_url(value):
    try:
        validate_url(value)
        return value if urlsplit(value).scheme == 'https' and len(value) <= 2000 else None
    except (TypeError, ValueError):
        return None


class KetoInfo(ui.Button):
    def __init__(self, data):
        super().__init__(label='Info', style=discord.ButtonStyle.secondary)
        self.data = data
    async def callback(self, interaction):
        lines = [f'**{key.title()}:** {str(self.data[key])[:32]}' for key in ('likes', 'comments', 'shares', 'plays') if self.data.get(key) is not None]
        await interaction.response.send_message(view=box(ui.TextDisplay('### Post Info\n' + ('\n'.join(lines) or 'No statistics available.'))), ephemeral=True)


class Keto(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.configs = {}
        self.seen = OrderedDict()
        self.lock = asyncio.Lock()
        self.active = {}
        self.transfers = asyncio.Semaphore(2)

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS keto_settings (guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
            delete_original INTEGER NOT NULL DEFAULT 0, restricted INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS keto_channels (guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, PRIMARY KEY(guild_id,channel_id));
        ''')
        await db.conn.commit()
        for gid, enabled, delete, restricted in await db.fetchall('SELECT guild_id,enabled,delete_original,restricted FROM keto_settings'):
            self.configs[gid] = {'enabled': bool(enabled), 'delete': bool(delete), 'restricted': bool(restricted), 'channels': set()}
        for gid, channel_id in await db.fetchall('SELECT guild_id,channel_id FROM keto_channels'):
            self.get_config(gid)['channels'].add(channel_id)

    def get_config(self, guild_id):
        return self.configs.setdefault(guild_id, {'enabled': False, 'delete': False, 'restricted': False, 'channels': set()})

    async def set_field(self, guild_id, field, value):
        column = {'enabled': 'enabled', 'delete': 'delete_original', 'restricted': 'restricted'}[field]
        await db.execute(f'INSERT INTO keto_settings (guild_id,{column}) VALUES (?,?) '
                         f'ON CONFLICT(guild_id) DO UPDATE SET {column}=excluded.{column}', guild_id, int(value))
        self.get_config(guild_id)[field] = bool(value)

    async def fetch_metadata(self, url):
        external = self.bot.get_cog('ExternalTools')
        if not external:
            return None
        host = (urlsplit(url).hostname or '').lower()
        if host.endswith('tiktok.com'):
            result = await external.get_object('https://www.tikwm.com/api/', {'url': url})
            data = result.get('data') if isinstance(result.get('data'), dict) else {}
            author = data.get('author') if isinstance(data.get('author'), dict) else {}
            if author:
                handle = str(author.get('unique_id') or '')[:100]
                video = data.get('play') or data.get('wmplay')
                return {'author': str(author.get('nickname') or handle or 'TikTok')[:100], 'handle': handle,
                        'author_url': 'https://www.tiktok.com/@' + quote(handle, safe='._') if handle else url,
                        'text': str(data.get('title') or '')[:300], 'image': data.get('cover') or data.get('origin_cover'),
                        'video': urljoin('https://www.tikwm.com/', video) if isinstance(video, str) and video else None,
                        'likes': data.get('digg_count'), 'comments': data.get('comment_count'),
                        'shares': data.get('share_count'), 'plays': data.get('play_count'), 'platform': 'tiktok'}
            data = await external.get_object('https://www.tiktok.com/oembed', {'url': url})
            if not data:
                return None
            return {'author': str(data.get('author_name') or 'TikTok')[:100], 'author_url': data.get('author_url') or url,
                    'text': str(data.get('title') or '')[:300], 'image': data.get('thumbnail_url'), 'platform': 'tiktok'}
        if host in ('twitter.com', 'www.twitter.com', 'x.com', 'www.x.com'):
            ident = re.search(r'/status/(\d+)', url)
            if not ident:
                return None
            data = await external.get_object('https://cdn.syndication.twimg.com/tweet-result', {'id': ident.group(1), 'lang': 'en'})
            author = data.get('user') if isinstance(data.get('user'), dict) else {}
            if not data or not author:
                return None
            handle = str(author.get('screen_name') or '')[:100]
            media = data.get('mediaDetails') if isinstance(data.get('mediaDetails'), list) else []
            first = media[0] if media and isinstance(media[0], dict) else {}
            return {'author': str(author.get('name') or handle or 'X')[:100], 'handle': handle,
                    'author_url': 'https://x.com/' + quote(handle, safe='_') if handle else url,
                    'text': str(data.get('text') or '')[:300], 'image': first.get('media_url_https'),
                    'likes': data.get('favorite_count'), 'comments': data.get('conversation_count'),
                    'shares': data.get('retweet_count'), 'platform': 'twitter'}
        if host in ('instagram.com', 'www.instagram.com'):
            match = re.search(r'/(?:p|reel|tv)/([\w-]+)', url)
            if not match:
                return None
            try:
                raw = await fetch_public('https://www.instagram.com/p/' + quote(match.group(1), safe='-_') + '/',
                                         limit=1_000_000, user_agent='facebookexternalhit/1.1')
                parser = OpenGraph()
                parser.feed(raw.decode('utf-8', errors='replace'))
            except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError):
                return None
            title = parser.values.get('title') or ''
            description = parser.values.get('description') or ''
            if not title and not description:
                return None
            match = re.search(r'@([\w.]+)', title)
            handle = match.group(1) if match else ''
            return {'author': title.split(' on Instagram')[0][:100] or 'Instagram', 'handle': handle,
                    'author_url': 'https://www.instagram.com/' + quote(handle, safe='._') if handle else url,
                    'text': description[:300], 'image': parser.values.get('image'), 'platform': 'instagram'}
        return None

    async def on_message(self, message):
        cfg = self.configs.get(message.guild.id)
        if not cfg or not cfg['enabled'] or (cfg['restricted'] and message.channel.id not in cfg['channels']):
            return False
        match = SOCIAL.search(message.content or '')
        if not match or message.id in self.seen:
            return False
        self.seen[message.id] = None
        if len(self.seen) > 4096:
            self.seen.popitem(last=False)
        ctx = await self.bot.get_context(message)
        if ctx.command:
            return False
        task = asyncio.current_task()
        self.active[task] = message.guild.id
        try:
            return await self.process(message, match.group(0), cfg['delete'])
        finally:
            self.active.pop(task, None)

    async def process(self, message, link, delete_original):
        data = await self.fetch_metadata(link)
        cfg = self.configs.get(message.guild.id)
        if not data or not cfg or not cfg['enabled'] or (cfg['restricted'] and message.channel.id not in cfg['channels']):
            return False
        async with self.transfers:
            cfg = self.configs.get(message.guild.id)
            if not cfg or not cfg['enabled'] or (cfg['restricted'] and message.channel.id not in cfg['channels']):
                return False
            author = discord.utils.escape_markdown(data.get('author') or 'Social')
            text = str(data.get('text') or '')[:300]
            header = f'### {author}\n{text}\n[Open post]({link})\n-# Shared by {discord.utils.escape_markdown(message.author.display_name)}'
            children = [ui.TextDisplay(header)]
            file = None
            video = https_url(data.get('video')) if data.get('platform') == 'tiktok' else None
            if video:
                try:
                    payload = await fetch_public(video, limit=min(8 * 1024 * 1024, message.guild.filesize_limit))
                    if payload[4:8] == b'ftyp':
                        file = discord.File(io.BytesIO(payload), filename='video.mp4')
                        children.append(ui.MediaGallery(discord.MediaGalleryItem(media='attachment://video.mp4')))
                except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError):
                    pass
            image = https_url(data.get('image'))
            if not file and image:
                children.append(ui.MediaGallery(discord.MediaGalleryItem(media=image)))
            buttons = ui.ActionRow()
            profile = https_url(data.get('author_url'))
            if profile:
                buttons.add_item(ui.Button(label='Author', url=profile, style=discord.ButtonStyle.link))
            buttons.add_item(KetoInfo(data))
            children.append(buttons)
            view = ui.LayoutView(timeout=1800)
            view.add_item(ui.Container(*children, accent_colour=ACCENT))
            try:
                kwargs = {'view': view, 'allowed_mentions': discord.AllowedMentions.none()}
                if file:
                    kwargs['file'] = file
                cfg = self.configs.get(message.guild.id)
                if not cfg or not cfg['enabled'] or (cfg['restricted'] and message.channel.id not in cfg['channels']):
                    return False
                await message.channel.send(**kwargs)
            except discord.HTTPException:
                return False
            finally:
                if file:
                    file.close()
            cfg = self.configs.get(message.guild.id)
            if cfg and cfg['enabled'] and cfg['delete'] and delete_original:
                try:
                    await message.delete()
                    return True
                except discord.HTTPException:
                    pass
            else:
                try:
                    await message.edit(suppress=True)
                except discord.HTTPException:
                    pass
            return False

    @commands.group(name='keto', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def keto(self, ctx):
        """Configure automatic TikTok, X and Instagram embeds."""
        cfg = self.get_config(ctx.guild.id)
        channels = ', '.join(f'<#{cid}>' for cid in cfg['channels']) or ('None' if cfg['restricted'] else 'All channels')
        text = (f'### Social Auto-Embed\n**Status:** {"On" if cfg["enabled"] else "Off"}\n'
                f'**Delete original:** {"On" if cfg["delete"] else "Off"}\n**Channels:** {channels}\n'
                '-# Use `keto on/off`, `keto delete`, `keto channel <channel>` or `keto all`.')
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @keto.command(name='on', aliases=['enable'])
    @commands.has_guild_permissions(manage_guild=True)
    async def on(self, ctx):
        async with self.lock:
            await self.set_field(ctx.guild.id, 'enabled', True)
        await ctx.send(view=success('Social auto-embed enabled.'))

    @keto.command(name='off', aliases=['disable'])
    @commands.has_guild_permissions(manage_guild=True)
    async def off(self, ctx):
        async with self.lock:
            await self.set_field(ctx.guild.id, 'enabled', False)
        pending = [task for task, guild_id in self.active.items() if guild_id == ctx.guild.id and task is not asyncio.current_task()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await ctx.send(view=success('Social auto-embed disabled.'))

    @keto.command(name='delete')
    @commands.has_guild_permissions(manage_guild=True)
    async def delete(self, ctx):
        async with self.lock:
            value = not self.get_config(ctx.guild.id)['delete']
            if value and not ctx.guild.me.guild_permissions.manage_messages:
                return await ctx.send(view=error('I need Manage Messages to delete original posts.'))
            await self.set_field(ctx.guild.id, 'delete', value)
        await ctx.send(view=success(f'Delete original: **{"On" if value else "Off"}**.'))

    @keto.command(name='channel')
    @commands.has_guild_permissions(manage_guild=True)
    async def channel(self, ctx, channel: discord.TextChannel):
        async with self.lock:
            cfg = self.get_config(ctx.guild.id)
            await self.set_field(ctx.guild.id, 'restricted', True)
            if channel.id in cfg['channels']:
                await db.execute('DELETE FROM keto_channels WHERE guild_id=? AND channel_id=?', ctx.guild.id, channel.id)
                cfg['channels'].discard(channel.id)
                label = 'removed from'
            else:
                await db.execute('INSERT OR IGNORE INTO keto_channels VALUES (?,?)', ctx.guild.id, channel.id)
                cfg['channels'].add(channel.id)
                label = 'added to'
        await ctx.send(view=success(f'{channel.mention} {label} the social auto-embed channels.'), allowed_mentions=discord.AllowedMentions.none())

    @keto.command(name='all')
    @commands.has_guild_permissions(manage_guild=True)
    async def all_channels(self, ctx):
        async with self.lock:
            await self.set_field(ctx.guild.id, 'restricted', False)
            await db.execute('DELETE FROM keto_channels WHERE guild_id=?', ctx.guild.id)
            self.get_config(ctx.guild.id)['channels'].clear()
        await ctx.send(view=success('Social auto-embed now runs in all channels.'))


async def setup(bot):
    await bot.add_cog(Keto(bot))
