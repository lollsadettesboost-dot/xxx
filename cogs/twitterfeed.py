"""Optional RSSHub feed reposts, separate from the profile-link command."""
import asyncio
import html
import logging
import re
import time
import weakref
import xml.etree.ElementTree as ET
from urllib.parse import urlencode, urlsplit

import aiohttp
import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.banners import banner
from utils.components import AdminPanel, TextModal, button, header, panel, row
from utils.public_fetch import fetch_public, validate_url
from utils.ui import box, error, sep, success

USER = re.compile(r'^[A-Za-z0-9_]{1,50}$')
STATUS = re.compile(r'/status(?:es)?/(\d+)')
TAGS = re.compile(r'<[^>]+>')


def feed_url(base, username, retweets=False, replies=False):
    url = f'{base.rstrip("/")}/twitter/user/{username}'
    if retweets or replies:
        url += '/' + urlencode({'includeReplies': int(bool(replies)), 'includeRts': int(bool(retweets))})
    return url


def parse_feed(data):
    """Parse bounded RSS and keep only identifiable Twitter status URLs."""
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('Feed must be UTF-8.') from exc
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, re.I):
        raise ValueError('External declarations are not supported.')
    root = ET.fromstring(text)
    if root.tag.lower() != 'rss':
        raise ValueError('The configured endpoint did not return an RSS feed.')
    items = []
    for item in root.findall('.//item')[:100]:
        title = item.findtext('title') or ''
        link = item.findtext('link') or ''
        match = STATUS.search(item.findtext('guid') or link) or STATUS.search(link)
        if not match:
            continue
        parsed = urlsplit(link)
        if parsed.scheme != 'https' or parsed.hostname not in ('x.com', 'twitter.com', 'www.twitter.com', 'www.x.com'):
            continue
        description = item.findtext('description') or ''
        media = [element.get('url', '') for element in item.findall('.//enclosure')]
        media += [element.get('url', '') for element in item.iter()
                  if element.tag.endswith('}content') and element.get('url')]
        media += re.findall(r'<img\b[^>]*\bsrc=["\']([^"\']+)', description, re.I)
        text = html.unescape(TAGS.sub(' ', description or title)).strip()
        items.append({'id': int(match.group(1)), 'title': title, 'link': link,
                      'text': re.sub(r'\s+', ' ', text)[:1200], 'media': media})
    return sorted(items, key=lambda item: item['id'])


class TwitterFeedPanel(AdminPanel):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog

    async def view(self):
        enabled, target, interval, media, retweets, replies, base, _ = await self.cog.config(self.guild_id)
        accounts = await db.fetchall('SELECT username FROM twitter_accounts WHERE guild_id=? ORDER BY username', self.guild_id)
        lines = ', '.join('@' + username for (username,) in accounts) or 'None'
        text = (f'### Twitter Feed\n**Status:** {"On" if enabled else "Off"}\n'
                f'**Target:** {f"<#{target}>" if target else "Not set"}\n**Interval:** {interval}s\n'
                f'**Accounts:** {lines[:1100]}\n**Media only:** {bool(media)} · **Retweets:** {bool(retweets)} · **Replies:** {bool(replies)}\n'
                f'**RSSHub:** {discord.utils.escape_markdown(base[:200])}\n'
                '-# Retweets and replies may require credentials on the RSSHub instance.')

        async def add(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                await self.run(i, self.cog.add.callback.__get__(self.cog), values[0].strip(), label=values[1].strip())
            await interaction.response.send_modal(TextModal('Add Account', [
                ('Username', '', False, True, '@username', 50), ('Label', '', False, False, '', 50)], submit))

        async def remove(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                await self.run(i, self.cog.remove.callback.__get__(self.cog), values[0].strip())
            await interaction.response.send_modal(TextModal('Remove Account', [('Username', '', False, True, '@username', 50)], submit))

        async def channel(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                match = re.fullmatch(r'(?:<#)?(\d+)>?', values[0].strip())
                target_channel = self.ctx.guild.get_channel(int(match[1])) if match else None
                if not isinstance(target_channel, discord.TextChannel):
                    return await i.response.send_message('Choose a text channel in this server.', ephemeral=True)
                await self.run(i, self.cog.channel.callback.__get__(self.cog), target_channel)
            await interaction.response.send_modal(TextModal('Feed Channel', [('Channel ID', str(target or ''), False, True)], submit))

        async def schedule(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                if not values[0].strip().isdigit():
                    return await i.response.send_message('Enter a whole number of seconds.', ephemeral=True)
                await self.run(i, self.cog.interval.callback.__get__(self.cog), int(values[0]))
            await interaction.response.send_modal(TextModal('Feed Interval', [('Seconds', str(interval), False, True)], submit))

        async def filters(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                choices = [value.strip().lower() for value in values]
                if any(value not in ('yes', 'no') for value in choices):
                    return await i.response.send_message('Enter yes or no for each filter.', ephemeral=True)
                async def save(ctx):
                    await db.execute('INSERT INTO twitter_feeds (guild_id,media_only,retweets,replies) VALUES (?,?,?,?) '
                                     'ON CONFLICT(guild_id) DO UPDATE SET media_only=excluded.media_only,retweets=excluded.retweets,replies=excluded.replies',
                                     self.guild_id, *(int(value == 'yes') for value in choices))
                    await ctx.send(view=success('Feed filters updated.'))
                await self.run(i, save)
            await interaction.response.send_modal(TextModal('Feed Filters', [
                ('Media only', 'yes' if media else 'no', False, True, 'yes or no'),
                ('Include retweets', 'yes' if retweets else 'no', False, True, 'yes or no'),
                ('Include replies', 'yes' if replies else 'no', False, True, 'yes or no')], submit))

        async def rsshub(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                await self.run(i, self.cog.rsshub.callback.__get__(self.cog), values[0].strip())
            await interaction.response.send_modal(TextModal('RSSHub', [('Base URL', base, False, True, 'https://...', 200)], submit))

        async def toggle(interaction):
            callback = self.cog.off if enabled else self.cog.on
            await self.run(interaction, callback.callback.__get__(self.cog))

        async def run_now(interaction):
            await self.run(interaction, self.cog.run.callback.__get__(self.cog))

        async def check(interaction):
            await self.run(interaction, self.cog.check.callback.__get__(self.cog))

        async def reset(interaction):
            if not await self.allowed(interaction):
                return
            async def confirm(i):
                await self.run(i, self.cog.reset.callback.__get__(self.cog))
            async def cancel(i):
                if await self.allowed(i):
                    await i.response.edit_message(view=await self.view())
            await interaction.response.edit_message(view=panel(ui.TextDisplay('Reset the Twitter feed configuration?'), sep(),
                row(button('Confirm Reset', confirm, discord.ButtonStyle.danger), button('Cancel', cancel))))

        return panel(banner('liability'), header(self.ctx.guild, '> Configure Twitter reposts.'), sep(), ui.TextDisplay(text), sep(),
                     row(button('Add Account', add), button('Remove Account', remove), button('Channel', channel), button('Interval', schedule), button('Check Feed', check)),
                     row(button('Filters', filters), button('RSSHub', rsshub), button('Disable' if enabled else 'Enable', toggle),
                         button('Run Now', run_now), button('Reset', reset)))


class TwitterFeed(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS twitter_feeds (
            guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, target_id INTEGER,
            interval INTEGER NOT NULL DEFAULT 600, media_only INTEGER NOT NULL DEFAULT 0,
            retweets INTEGER NOT NULL DEFAULT 0, replies INTEGER NOT NULL DEFAULT 0,
            base TEXT NOT NULL DEFAULT 'https://rsshub.app', next_run INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS twitter_accounts (
            guild_id INTEGER NOT NULL, username TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', cursor TEXT,
            PRIMARY KEY(guild_id, username));
        ''')
        await db.conn.commit()
        self.poll_loop.start()

    async def cog_unload(self):
        task = self.poll_loop.get_task()
        self.poll_loop.cancel()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass

    def lock_for(self, guild_id):
        return self.locks.setdefault(guild_id, asyncio.Lock())

    async def config(self, guild_id):
        row = await db.fetchone('SELECT enabled,target_id,interval,media_only,retweets,replies,base,next_run FROM twitter_feeds WHERE guild_id=?', guild_id)
        return row or (0, None, 600, 0, 0, 0, 'https://rsshub.app', 0)

    async def set_field(self, guild_id, field, value):
        if field not in ('enabled', 'target_id', 'interval', 'media_only', 'retweets', 'replies', 'base', 'next_run'):
            raise ValueError('Unknown feed setting.')
        await db.execute(f'INSERT INTO twitter_feeds (guild_id,{field}) VALUES (?,?) '
                         f'ON CONFLICT(guild_id) DO UPDATE SET {field}=excluded.{field}', guild_id, value)

    async def run_feed(self, guild_id, force=False):
        lock = self.lock_for(guild_id)
        if lock.locked():
            return None
        async with lock:
            enabled, target_id, interval, media_only, retweets, replies, base, _ = await self.config(guild_id)
            if not (enabled or force) or not target_id:
                return None
            guild = self.bot.get_guild(guild_id)
            channel = guild and guild.get_channel(target_id)
            if not channel:
                return (0, 1)
            accounts = await db.fetchall('SELECT username,label,cursor FROM twitter_accounts WHERE guild_id=? ORDER BY username', guild_id)
            if not accounts:
                return None
            posted = errors = 0
            for username, label, cursor in accounts:
                # An administrator can disable the schedule while a previous fetch is running.
                if not force and not (await self.config(guild_id))[0]:
                    break
                try:
                    data = await fetch_public(feed_url(base, username, retweets, replies), limit=1_000_000)
                    items = parse_feed(data)
                except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, ET.ParseError):
                    errors += 1
                    continue
                if not items:
                    continue
                if cursor is None:
                    await db.execute('UPDATE twitter_accounts SET cursor=? WHERE guild_id=? AND username=? AND cursor IS NULL',
                                     str(items[-1]['id']), guild_id, username)
                    continue
                for item in items:
                    current = await self.config(guild_id)
                    if (not force and not current[0]) or current[1] != target_id:
                        return (posted, errors)
                    if item['id'] <= int(cursor):
                        continue
                    filtered = ((not retweets and item['title'].startswith('RT @')) or
                                (not replies and re.match(r'^@\w', item['title'])) or
                                (media_only and not item['media']))
                    if not filtered:
                        label_text = f' · {discord.utils.escape_markdown(label)}' if label else ''
                        body = f'### @{username}{label_text}\n{item["text"]}\n{item["link"]}'
                        content = [ui.TextDisplay(body)]
                        for candidate in item['media']:
                            try:
                                validate_url(candidate)
                                parsed = urlsplit(candidate)
                                if parsed.scheme == 'https' and len(candidate) <= 2000 and re.search(r'\.(?:png|jpe?g|gif|webp)$', parsed.path, re.I):
                                    content.append(ui.MediaGallery(discord.MediaGalleryItem(media=candidate)))
                                    break
                            except ValueError:
                                continue
                        try:
                            await channel.send(view=box(*content), allowed_mentions=discord.AllowedMentions.none())
                        except discord.HTTPException:
                            errors += 1
                            break
                        posted += 1
                    cursor = str(item['id'])
                    await db.execute('UPDATE twitter_accounts SET cursor=? WHERE guild_id=? AND username=?', cursor, guild_id, username)
            return (posted, errors)

    @tasks.loop(seconds=30)
    async def poll_loop(self):
        now = int(time.time())
        rows = await db.fetchall('SELECT guild_id,interval FROM twitter_feeds WHERE enabled=1 AND next_run<=?', now)
        for guild_id, interval in rows:
            await self.set_field(guild_id, 'next_run', now + interval)
            try:
                await self.run_feed(guild_id)
            except Exception:
                logging.exception('Twitter feed failed for guild %s', guild_id)

    @poll_loop.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    @commands.group(name='twitterfeed', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def twitterfeed(self, ctx):
        """Configure automatic Twitter/X reposts from RSSHub."""
        await ctx.send(view=await TwitterFeedPanel(ctx, self).view(), allowed_mentions=discord.AllowedMentions.none())

    @twitterfeed.command(name='add')
    @commands.has_guild_permissions(administrator=True)
    async def add(self, ctx, username: str, *, label: str = ''):
        username = username.lstrip('@').lower()
        if not USER.fullmatch(username) or len(label) > 50:
            return await ctx.send(view=error('Choose a valid username and a label of at most 50 characters.'))
        async with self.lock_for(ctx.guild.id):
            rows = await db.fetchall('SELECT username FROM twitter_accounts WHERE guild_id=?', ctx.guild.id)
            if any(row[0] == username for row in rows):
                return await ctx.send(view=error('That account is already configured.'))
            if len(rows) >= 20:
                return await ctx.send(view=error('At most 20 accounts can be configured.'))
            await db.execute('INSERT INTO twitter_accounts (guild_id,username,label) VALUES (?,?,?)', ctx.guild.id, username, label)
        await ctx.send(view=success(f'Added **@{username}**. Existing posts will not be reposted on the first check.'))

    @twitterfeed.command(name='remove')
    @commands.has_guild_permissions(administrator=True)
    async def remove(self, ctx, username: str):
        username = username.lstrip('@').lower()
        async with self.lock_for(ctx.guild.id):
            await db.execute('DELETE FROM twitter_accounts WHERE guild_id=? AND username=?', ctx.guild.id, username)
        await ctx.send(view=success('Account removed from the feed.'))

    @twitterfeed.command(name='channel')
    @commands.has_guild_permissions(administrator=True)
    async def channel(self, ctx, channel: discord.TextChannel):
        permissions = channel.permissions_for(ctx.guild.me)
        if not permissions.view_channel or not permissions.send_messages:
            return await ctx.send(view=error('I need access and permission to send in that channel.'))
        await self.set_field(ctx.guild.id, 'target_id', channel.id)
        async with self.lock_for(ctx.guild.id):
            pass
        await ctx.send(view=success(f'Feed target set to {channel.mention}.'), allowed_mentions=discord.AllowedMentions.none())

    @twitterfeed.command(name='interval')
    @commands.has_guild_permissions(administrator=True)
    async def interval(self, ctx, seconds: int):
        if not 60 <= seconds <= 86400:
            return await ctx.send(view=error('Choose 60–86,400 seconds.'))
        await self.set_field(ctx.guild.id, 'interval', seconds)
        await ctx.send(view=success(f'Feed interval set to **{seconds} seconds**.'))

    @twitterfeed.command(name='filter')
    @commands.has_guild_permissions(administrator=True)
    async def filter(self, ctx, option: str, enabled: bool):
        fields = {'media': 'media_only', 'retweets': 'retweets', 'replies': 'replies'}
        field = fields.get(option.lower())
        if not field:
            return await ctx.send(view=error('Choose `media`, `retweets` or `replies`, followed by `true` or `false`.'))
        await self.set_field(ctx.guild.id, field, int(enabled))
        await ctx.send(view=success(f'Feed filter **{option.lower()}** set to **{enabled}**.'))

    @twitterfeed.command(name='rsshub')
    @commands.has_guild_permissions(administrator=True)
    async def rsshub(self, ctx, base: str):
        try:
            validate_url(base)
            parsed = urlsplit(base)
            if parsed.query or parsed.fragment or len(base) > 200:
                raise ValueError()
        except ValueError:
            return await ctx.send(view=error('Choose a public HTTP(S) base URL without a query or fragment.'))
        await self.set_field(ctx.guild.id, 'base', base.rstrip('/'))
        await ctx.send(view=success('RSSHub base URL updated.'))

    @twitterfeed.command(name='on')
    @commands.has_guild_permissions(administrator=True)
    async def on(self, ctx):
        cfg = await self.config(ctx.guild.id)
        accounts = await db.fetchone('SELECT 1 FROM twitter_accounts WHERE guild_id=?', ctx.guild.id)
        if not cfg[1] or not accounts:
            return await ctx.send(view=error('Set a target channel and at least one account first.'))
        await db.execute('INSERT INTO twitter_feeds (guild_id,enabled,next_run) VALUES (?,1,0) '
                         'ON CONFLICT(guild_id) DO UPDATE SET enabled=1,next_run=0', ctx.guild.id)
        await ctx.send(view=success('Twitter feed enabled.'))

    @twitterfeed.command(name='off')
    @commands.has_guild_permissions(administrator=True)
    async def off(self, ctx):
        await self.set_field(ctx.guild.id, 'enabled', 0)
        async with self.lock_for(ctx.guild.id):
            pass
        await ctx.send(view=success('Twitter feed disabled.'))

    @twitterfeed.command(name='run')
    @commands.has_guild_permissions(administrator=True)
    async def run(self, ctx):
        result = await self.run_feed(ctx.guild.id, force=True)
        if result is None:
            return await ctx.send(view=error('Set a target first or wait for the current check to finish.'))
        await ctx.send(view=box(ui.TextDisplay(f'Posted **{result[0]}** updates · **{result[1]}** errors.')))

    @twitterfeed.command(name='check')
    @commands.has_guild_permissions(administrator=True)
    async def check(self, ctx):
        """Check the configured feed without posting or advancing its cursor."""
        _, _, _, _, retweets, replies, base, _ = await self.config(ctx.guild.id)
        account = await db.fetchone('SELECT username FROM twitter_accounts WHERE guild_id=? ORDER BY username LIMIT 1', ctx.guild.id)
        if not account:
            return await ctx.send(view=error('Add an account before checking the feed.'))
        try:
            data = await fetch_public(feed_url(base, account[0], retweets, replies), limit=1_000_000)
            items = parse_feed(data)
        except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, ET.ParseError):
            return await ctx.send(view=error('The RSSHub feed could not be reached or parsed. Check the instance URL and its Twitter configuration.'))
        await ctx.send(view=success(f'Feed reachable: **{len(items)}** supported posts found. No messages were posted.'))

    @twitterfeed.command(name='reset')
    @commands.has_guild_permissions(administrator=True)
    async def reset(self, ctx):
        async with self.lock_for(ctx.guild.id):
            await db.execute('DELETE FROM twitter_accounts WHERE guild_id=?', ctx.guild.id)
            await db.execute('DELETE FROM twitter_feeds WHERE guild_id=?', ctx.guild.id)
        await ctx.send(view=success('Twitter feed configuration reset.'))


async def setup(bot):
    await bot.add_cog(TwitterFeed(bot))
