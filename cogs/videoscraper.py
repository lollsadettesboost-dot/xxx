"""Opt-in scheduled reposts of videos from explicitly accessible channels."""
import asyncio
import io
import logging
import os
import random
import re
import time
import weakref
from urllib.parse import parse_qs, urlsplit

import aiohttp
import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.banners import banner
from utils.components import AdminPanel, TextModal, _PanelContext, button, header, panel, row
from utils.public_fetch import TemporaryFetchError, fetch_public, validate_url
from utils.ui import box, error, sep, success
from utils.video_store import StoreUnavailable, VideoStore

VIDEO = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif)(?:[?#].*)?$', re.I)
URL = re.compile(r'https?://[^\s<>"\')\]]+', re.I)
SAFE_NAME = re.compile(r'[^A-Za-z0-9._-]')


def parse_interval(value):
    """Accept the source panel's s/m/h/d intervals and existing bare seconds."""
    match = re.fullmatch(r'\s*(\d+)\s*([smhd]?)\s*', value, re.I)
    if not match:
        return None
    return int(match[1]) * {'': 1, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[match[2].lower()]


def format_interval(seconds):
    for suffix, unit in (('d', 86400), ('h', 3600), ('m', 60)):
        if seconds % unit == 0:
            return f'{seconds // unit}{suffix}'
    return f'{seconds}s'


def post_delay(count, interval, randomize):
    delay = max(30, interval / max(1, count))
    if randomize:
        delay *= random.uniform(.5, 1.5)
    return max(30, int(delay))


def video_urls(message):
    """Collect unique video URLs in the order in which the source presents them."""
    urls = []
    def add(value):
        if not isinstance(value, str):
            return
        value = value.rstrip(')>.,')
        try:
            parsed = urlsplit(value)
        except ValueError:
            return
        if parsed.hostname and parsed.hostname.lower() in ('fxtwitter.com', 'vxtwitter.com', 'fixupx.com',
                                                             'api.fxtwitter.com', 'api.vxtwitter.com'):
            query = parse_qs(parsed.query)
            embedded = query.get('url') or query.get('video_url', [])
            if embedded:
                value = embedded[0]
        if VIDEO.search(value) and value not in urls:
            try:
                validate_url(value)
            except ValueError:
                return
            urls.append(value)
    for attachment in message.attachments:
        if VIDEO.search(attachment.filename):
            add(attachment.url)
    for value in URL.findall(message.content or ''):
        add(value)
    for embed in message.embeds:
        video = embed.video
        for candidate in (getattr(video, 'url', None), getattr(video, 'proxy_url', None), embed.url):
            add(candidate)
    return urls


class VideoScraperPanel(AdminPanel):
    """Interactive scraper setup using the bot's standard panel components."""
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        self.message = None
        self.page = 'main'

    async def run(self, interaction, callback, *args, **kwargs):
        if not await self.allowed(interaction):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            await callback(_PanelContext(self.ctx, interaction), *args, **kwargs)
            message = self.message or interaction.message
            if message:
                await message.edit(view=await self.view())
        except StoreUnavailable:
            await interaction.followup.send('Video scraper storage is unavailable. Check the current state before retrying.', ephemeral=True)

    async def navigate(self, interaction, page):
        if not await self.allowed(interaction):
            return
        previous, self.page = self.page, page
        try:
            view = await self.view()
        except StoreUnavailable:
            self.page = previous
            return await interaction.response.send_message('Video scraper storage is unavailable. Check PostgreSQL and retry.', ephemeral=True)
        await interaction.response.edit_message(view=view)

    async def appearance_view(self):
        cfg = await self.cog.config(self.guild_id)
        values = {'Color': f'#{cfg[9]:06X}', 'Title': cfg[6], 'Description': cfg[7], 'Footer': cfg[8]}
        text = '### Video Embed Style · Config Panel\nCustomize the appearance of reposted videos.\n' + '\n'.join(
            f'**{key}:** {discord.utils.escape_markdown(value) if value else "*(not set)*"}'
            for key, value in values.items())

        def edit(field):
            async def open_modal(interaction):
                if not await self.allowed(interaction):
                    return
                async def submit(i, inputs):
                    await self.run(i, self.cog.embed.callback.__get__(self.cog), field.lower(),
                                   value=inputs[0].strip() or 'clear')
                limits = {'Color': 7, 'Title': 1000, 'Description': 2000, 'Footer': 500}
                await interaction.response.send_modal(TextModal(f'Set Embed {field}', [
                    (field, values[field], field == 'Description', field == 'Color', '', limits[field])], submit))
            return open_modal

        async def back(interaction):
            await self.navigate(interaction, 'main')

        return panel(banner('liability'), ui.TextDisplay(text), sep(),
                     row(*(button(name, edit(name)) for name in values)), row(button('Back', back)), timeout=3600)

    async def view(self):
        if self.page == 'appearance':
            return await self.appearance_view()
        enabled, target, count, interval, jitter, prefix, title, description, footer, colour, next_run = await self.cog.config(self.guild_id)
        rows = await self.cog.store.fetchall('SELECT channel_id,label,operator_id FROM video_scraper_sources WHERE guild_id=?', self.guild_id)
        sources = '\n'.join(f'`{index:02}.` {discord.utils.escape_markdown(label or str(cid))} `{cid}`'
                            + (' (verify)' if not operator else '')
                            for index, (cid, label, operator) in enumerate(rows, 1)) or '*(none)*'
        pending = any(not operator for _, _, operator in rows)
        storage = ('PostgreSQL' if self.cog.store.url else
                   'persistent volume' if os.path.islink('data') else
                   'local only; configure PostgreSQL or a persistent volume')
        next_text = f'<t:{next_run}:R>' if enabled and next_run else ('Scheduling…' if enabled else '*(scraper off)*')
        text = (f'### Video Scraper · Config Panel\n> Automatically repost videos from source channels.\n'
                f'**Status:** {"Running" if enabled else "Off"}\n**Storage:** {storage}\n**Schedule:** {count} videos every {format_interval(interval)}'
                f'{" (±50% jitter)" if jitter else ""}\n**Next run:** {next_text}\n'
                f'**Target channel:** {f"<#{target}>" if target else "*(not set)*"}\n'
                f'**Source channels:**\n{sources[:1400]}\n**Rename videos to:** `{discord.utils.escape_markdown(prefix)}`'
                '\n-# The scraper cycles old videos.'
                + ('\n-# Press Verify Sources. The bot and this administrator need View Channel and Read Message History in each source.' if pending else ''))

        async def add(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                if not values[0].strip().isdigit():
                    return await i.response.send_message('Enter a numeric channel ID.', ephemeral=True)
                await self.run(i, self.cog.add.callback.__get__(self.cog), int(values[0]), label=values[1].strip())
            await interaction.response.send_modal(TextModal('Add Video Source', [
                ('Channel ID', '', False, True), ('Label', '', False, False, '', 80)], submit))

        async def remove(interaction):
            if not await self.allowed(interaction):
                return
            try:
                current = await self.cog.store.fetchall('SELECT channel_id,label FROM video_scraper_sources WHERE guild_id=?', self.guild_id)
            except StoreUnavailable:
                return await interaction.response.send_message('Video scraper storage is unavailable. Check PostgreSQL and retry.', ephemeral=True)
            if not current:
                return await interaction.response.send_message('No sources to remove.', ephemeral=True)
            select = ui.Select(placeholder='Select a source to remove…', options=[
                discord.SelectOption(label=f'{index}. {label or f"Channel {cid}"}'[:100],
                                     description=f'ID: {cid}', value=str(cid))
                for index, (cid, label) in enumerate(current, 1)])
            async def selected(i):
                await self.run(i, self.cog.remove.callback.__get__(self.cog), int(select.values[0]))
            select.callback = selected
            await interaction.response.send_message(view=panel(ui.TextDisplay('Which source would you like to remove?'),
                                                               row(select), timeout=3600), ephemeral=True)

        async def target_button(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                match = re.fullmatch(r'(?:<#)?(\d+)>?', values[0].strip())
                channel = self.ctx.guild.get_channel(int(match[1])) if match else None
                if not isinstance(channel, discord.TextChannel):
                    return await i.response.send_message('Choose a text channel in this server.', ephemeral=True)
                await self.run(i, self.cog.target.callback.__get__(self.cog), channel)
            await interaction.response.send_modal(TextModal('Video Target', [('Channel ID', str(target or ''), False, True)], submit))

        async def schedule(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                choice = values[2].strip().lower()
                seconds = parse_interval(values[1])
                if not values[0].strip().isdigit() or seconds is None or choice not in ('yes', 'no', 'y', 'n', 'true', 'false', '1', '0'):
                    return await i.response.send_message('Enter a count, an interval such as 30m or 1h, and yes or no.', ephemeral=True)
                await self.run(i, self.cog.schedule.callback.__get__(self.cog), int(values[0]), seconds,
                               choice in ('yes', 'y', 'true', '1'))
            await interaction.response.send_modal(TextModal('Video Schedule', [
                ('Posts', str(count), False, True), ('Interval (e.g. 30m or 1h)', format_interval(interval), False, True),
                ('Randomize timing', 'yes' if jitter else 'no', False, True, 'yes or no')], submit))

        async def toggle(interaction):
            callback = self.cog.off if enabled else self.cog.on
            await self.run(interaction, callback.callback.__get__(self.cog))

        async def run_now(interaction):
            await self.run(interaction, self.cog.run.callback.__get__(self.cog))

        async def verify_sources(interaction):
            async def verify(ctx):
                verified, inaccessible = 0, []
                async with self.cog.lock_for(self.guild_id):
                    sources = await self.cog.store.fetchall('SELECT channel_id FROM video_scraper_sources WHERE guild_id=? AND operator_id=0', self.guild_id)
                    for (channel_id,) in sources:
                        channel = await self.cog.resolve_source(channel_id)
                        reason = await self.cog.source_problem(channel, ctx.author.id)
                        if reason:
                            inaccessible.append(f'`{channel_id}`: {reason}')
                            continue
                        await self.cog.store.execute('UPDATE video_scraper_sources SET operator_id=? '
                                         'WHERE guild_id=? AND channel_id=? AND operator_id=0', ctx.author.id, self.guild_id, channel_id)
                        verified += 1
                details = '\n'.join(inaccessible)
                await ctx.send(view=success(f'Verified {verified} sources. {len(inaccessible)} still need access.'
                                            + (f'\n{details[:1500]}' if details else '')))
            await self.run(interaction, verify)

        async def appearance(interaction):
            await self.navigate(interaction, 'appearance')

        async def rename(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                await self.run(i, self.cog.rename.callback.__get__(self.cog), prefix=values[0])
            await interaction.response.send_modal(TextModal('Rename Videos To…', [
                ('Filename prefix', prefix[:70], False, True, '', 70)], submit))

        async def reset(interaction):
            if not await self.allowed(interaction):
                return
            async def confirm(i):
                await self.run(i, self.cog.reset.callback.__get__(self.cog))
            async def cancel(i):
                await self.navigate(i, 'main')
            await interaction.response.edit_message(view=panel(
                ui.TextDisplay('Reset the video scraper configuration?'), sep(),
                row(button('Confirm Reset', confirm, discord.ButtonStyle.danger), button('Cancel', cancel))))

        actions = [button('Verify Sources', verify_sources)] if pending else []
        return panel(banner('liability'), header(self.ctx.guild, '> Configure video reposts.'), sep(), ui.TextDisplay(text), sep(),
                     row(button('Stop Scraper' if enabled else 'Start Scraper', toggle,
                                discord.ButtonStyle.danger if enabled else discord.ButtonStyle.success), button('Run Now', run_now)),
                     row(button('Add Source', add), button('Remove Source', remove, disabled=not rows), button('Set Target', target_button)),
                     row(button('Schedule', schedule), button('Rename Prefix', rename), button('Appearance', appearance),
                         button('Reset All', reset, discord.ButtonStyle.danger)), row(*actions) if actions else None, timeout=3600)


class VideoScraper(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()
        self.transfers = asyncio.Semaphore(2)
        self.store = VideoStore()

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS video_scrapers (
            guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, target_id INTEGER,
            count INTEGER NOT NULL DEFAULT 5, interval INTEGER NOT NULL DEFAULT 3600,
            randomize INTEGER NOT NULL DEFAULT 1, prefix TEXT NOT NULL DEFAULT 'liability',
            title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', footer TEXT NOT NULL DEFAULT '',
            colour INTEGER NOT NULL DEFAULT 16777215, next_run INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS video_scraper_sources (
            guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, operator_id INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT '', cursor INTEGER, item_index INTEGER NOT NULL DEFAULT -1,
            PRIMARY KEY(guild_id,channel_id));
        ''')
        await db.conn.commit()
        self.scraper_loop.start()

    async def cog_unload(self):
        task = self.scraper_loop.get_task()
        self.scraper_loop.cancel()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.store.close()

    def lock_for(self, guild_id):
        return self.locks.setdefault(guild_id, asyncio.Lock())

    async def config(self, guild_id):
        row = await self.store.fetchone('SELECT enabled,target_id,count,interval,randomize,prefix,title,description,footer,colour,next_run FROM video_scrapers WHERE guild_id=?', guild_id)
        return row or (0, None, 5, 3600, 1, 'liability', '', '', '', 0xFFFFFF, 0)

    async def set_field(self, guild_id, field, value):
        if field not in ('enabled', 'target_id', 'count', 'interval', 'randomize', 'prefix', 'title', 'description', 'footer', 'colour', 'next_run'):
            raise ValueError('Unknown scraper setting.')
        await self.store.execute(f'INSERT INTO video_scrapers (guild_id,{field}) VALUES (?,?) '
                         f'ON CONFLICT(guild_id) DO UPDATE SET {field}=excluded.{field}', guild_id, value)

    async def source_problem(self, channel, operator_id):
        if not operator_id:
            return 'Press Verify Sources before using this imported source.'
        if not channel or not getattr(channel, 'guild', None) or not hasattr(channel, 'history'):
            return 'Source unavailable; check that the bot can access the channel.'
        guild = channel.guild
        try:
            actor = await guild.fetch_member(operator_id)
        except (discord.HTTPException, asyncio.TimeoutError):
            return 'The verifying administrator is unavailable in the source server.'
        bot_member = guild.me
        if not bot_member:
            bot_id = getattr(getattr(self.bot, 'user', None), 'id', None)
            if bot_id:
                try:
                    bot_member = await guild.fetch_member(bot_id)
                except (discord.HTTPException, asyncio.TimeoutError):
                    pass
        if not bot_member:
            return 'Bot membership in the source server is unavailable.'
        actor_perms, bot_perms = channel.permissions_for(actor), channel.permissions_for(bot_member)
        if not actor_perms.view_channel or not actor_perms.read_message_history:
            return 'The verifying administrator needs View Channel and Read Message History.'
        if not bot_perms.view_channel or not bot_perms.read_message_history:
            return 'The bot needs View Channel and Read Message History.'
        return None

    async def source_access(self, channel, operator_id):
        return await self.source_problem(channel, operator_id) is None

    async def resolve_source(self, channel_id):
        channel = self.bot.get_channel(channel_id)
        if channel is None and hasattr(self.bot, 'fetch_channel'):
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.HTTPException, asyncio.TimeoutError):
                return None
        return channel

    async def cursor(self, guild_id, channel_id, message_id, index):
        await self.store.execute('UPDATE video_scraper_sources SET cursor=?, item_index=? WHERE guild_id=? AND channel_id=?',
                         message_id, index, guild_id, channel_id)

    async def run_scraper(self, guild_id, *, force=False):
        async with self.store.run_guard(guild_id) as acquired:
            if not acquired:
                return None
            return await self._run_scraper(guild_id, force=force)

    async def _run_scraper(self, guild_id, *, force=False):
        lock = self.lock_for(guild_id)
        if lock.locked():
            return None
        async with lock:
            cfg = await self.config(guild_id)
            enabled, target_id, _, _, _, prefix, title, description, footer, colour, _ = cfg
            guild = self.bot.get_guild(guild_id)
            target = guild and guild.get_channel(target_id)
            if not (enabled or force) or not target or not guild.me:
                return None
            permissions = target.permissions_for(guild.me)
            if not permissions.view_channel or not permissions.send_messages or not permissions.attach_files:
                return (0, 1)
            sources = await self.store.fetchall('SELECT channel_id,operator_id,cursor,item_index FROM video_scraper_sources WHERE guild_id=?', guild_id)
            if not sources:
                return None
            random.shuffle(sources)
            skipped = 0
            for channel_id, operator_id, cursor, item_index in sources:
                channel = await self.resolve_source(channel_id)
                if not await self.source_access(channel, operator_id):
                    skipped += 1
                    continue
                pending = None
                if cursor is not None and item_index < 1000000:
                    try:
                        pending = await channel.fetch_message(cursor)
                    except discord.NotFound:
                        pass
                    except (discord.HTTPException, asyncio.TimeoutError):
                        skipped += 1
                        continue
                async def process(message, start):
                    urls = video_urls(message)
                    if not urls:
                        return 'empty'
                    for index, url in enumerate(urls):
                        if index < start:
                            continue
                        current = await self.config(guild_id)
                        if (not force and not current[0]) or current[1] != target_id:
                            return 'stopped'
                        if not await self.source_access(channel, operator_id):
                            return 'stopped'
                        async with self.transfers:
                            current = await self.config(guild_id)
                            if (not force and not current[0]) or current[1] != target_id:
                                return 'stopped'
                            try:
                                limit = min(25 * 1024 * 1024, guild.filesize_limit)
                                data = await fetch_public(url, limit=limit)
                            except TemporaryFetchError:
                                return 'source_failed'
                            except ValueError:
                                await self.cursor(guild_id, channel_id, message.id, index)
                                continue
                            except (OSError, asyncio.TimeoutError, aiohttp.ClientError):
                                return 'source_failed'
                            current = await self.config(guild_id)
                            configured = await self.store.fetchone('SELECT operator_id FROM video_scraper_sources '
                                                                   'WHERE guild_id=? AND channel_id=?', guild_id, channel_id)
                            if ((not force and not current[0]) or current[1] != target_id or
                                    not configured or configured[0] != operator_id or
                                    not await self.source_access(channel, operator_id)):
                                return 'stopped'
                            extension = urlsplit(url).path.rsplit('.', 1)[-1].lower()
                            filename = (SAFE_NAME.sub('_', prefix).strip('.')[:70] or 'liability') + '.' + extension
                            children = []
                            if title:
                                children.append(ui.TextDisplay(title[:1000]))
                            if description:
                                children.append(ui.TextDisplay(description[:2000]))
                            children.append(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
                            children.append(ui.MediaGallery(discord.MediaGalleryItem(media=f'attachment://{filename}')))
                            clean_footer = re.sub(r'^(?:-#\s*)+', '', footer.strip()).strip()
                            if clean_footer:
                                children.append(ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
                                children.append(ui.TextDisplay('-# ' + clean_footer[:500]))
                            view = ui.LayoutView(timeout=None)
                            view.add_item(ui.Container(*children, accent_colour=colour))
                            file = discord.File(io.BytesIO(data), filename=filename)
                            try:
                                await target.send(view=view, file=file, allowed_mentions=discord.AllowedMentions.none())
                            except (discord.HTTPException, asyncio.TimeoutError):
                                return 'failed'
                            finally:
                                file.close()
                            await self.cursor(guild_id, channel_id, message.id, index)
                            return 'posted'
                    await self.cursor(guild_id, channel_id, message.id, 1000000)
                    return 'continue'
                if pending:
                    outcome = await process(pending, item_index + 1)
                    if outcome == 'empty':
                        await self.cursor(guild_id, channel_id, pending.id, 1000000)
                    if outcome == 'posted':
                        return (1, skipped)
                    if outcome in ('failed', 'stopped'):
                        return (0, skipped + (outcome == 'failed'))
                    if outcome == 'source_failed':
                        skipped += 1
                        continue
                try:
                    after = discord.Object(id=cursor) if cursor else None
                    scanned = 0
                    uncommitted = None
                    outcome = None
                    async for message in channel.history(limit=2000, after=after, oldest_first=True):
                        scanned += 1
                        outcome = await process(message, 0)
                        if outcome == 'empty':
                            uncommitted = message.id
                            if scanned % 50 == 0:
                                await self.cursor(guild_id, channel_id, uncommitted, 1000000)
                                uncommitted = None
                        elif outcome == 'continue':
                            uncommitted = None
                        if outcome == 'posted':
                            return (1, skipped)
                        if outcome in ('failed', 'stopped'):
                            return (0, skipped + (outcome == 'failed'))
                        if outcome == 'source_failed':
                            skipped += 1
                            break
                    if uncommitted is not None:
                        await self.cursor(guild_id, channel_id, uncommitted, 1000000)
                    if outcome == 'source_failed':
                        continue
                except (discord.HTTPException, asyncio.TimeoutError):
                    skipped += 1
                    continue
                if scanned >= 2000:
                    continue
                # The source intentionally cycles when it reaches the end.
                await self.cursor(guild_id, channel_id, None, -1)
            return (0, skipped)

    @tasks.loop(seconds=30)
    async def scraper_loop(self):
        now = int(time.time())
        try:
            rows = await self.store.fetchall('SELECT guild_id,count,interval,randomize FROM video_scrapers WHERE enabled=1 AND next_run<=?', now)
        except StoreUnavailable:
            return
        for guild_id, count, interval, randomize in rows:
            try:
                if not await self.store.claim(guild_id, now, now + post_delay(count, interval, randomize)):
                    continue
                await self.run_scraper(guild_id)
            except StoreUnavailable:
                continue
            except Exception:
                logging.exception('Video scraper failed for guild %s', guild_id)

    @scraper_loop.before_loop
    async def before_scraper(self):
        await self.bot.wait_until_ready()

    @commands.group(name='config', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def config_panel(self, ctx):
        """Configure the video scraper."""
        panel_ = VideoScraperPanel(ctx, self)
        panel_.message = await ctx.send(view=await panel_.view(), allowed_mentions=discord.AllowedMentions.none())

    @config_panel.command(name='add')
    @commands.has_guild_permissions(administrator=True)
    async def add(self, ctx, channel_id: int, *, label: str = ''):
        channel = await self.resolve_source(channel_id)
        if len(label) > 80 or not await self.source_access(channel, ctx.author.id):
            return await ctx.send(view=error('Choose a text source you and I can view and read; labels are at most 80 characters.'))
        async with self.lock_for(ctx.guild.id):
            if (await self.config(ctx.guild.id))[1] == channel_id:
                return await ctx.send(view=error('The source and target must be different channels.'))
            rows = await self.store.fetchall('SELECT channel_id FROM video_scraper_sources WHERE guild_id=?', ctx.guild.id)
            if len(rows) >= 20 and not any(row[0] == channel_id for row in rows):
                return await ctx.send(view=error('At most 20 sources are supported.'))
            await self.store.execute('INSERT INTO video_scraper_sources (guild_id,channel_id,operator_id,label) VALUES (?,?,?,?) '
                             'ON CONFLICT(guild_id,channel_id) DO UPDATE SET operator_id=excluded.operator_id,label=excluded.label',
                             ctx.guild.id, channel_id, ctx.author.id, label)
        await ctx.send(view=success('Video source added.'))

    @config_panel.command(name='remove')
    @commands.has_guild_permissions(administrator=True)
    async def remove(self, ctx, channel_id: int):
        async with self.lock_for(ctx.guild.id):
            await self.store.execute('DELETE FROM video_scraper_sources WHERE guild_id=? AND channel_id=?', ctx.guild.id, channel_id)
        await ctx.send(view=success('Video source removed.'))

    @config_panel.command(name='target')
    @commands.has_guild_permissions(administrator=True)
    async def target(self, ctx, channel: discord.TextChannel):
        perms = channel.permissions_for(ctx.guild.me)
        if not perms.view_channel or not perms.send_messages or not perms.attach_files:
            return await ctx.send(view=error('I need View Channel, Send Messages and Attach Files there.'))
        async with self.lock_for(ctx.guild.id):
            if await self.store.fetchone('SELECT 1 FROM video_scraper_sources WHERE guild_id=? AND channel_id=?', ctx.guild.id, channel.id):
                return await ctx.send(view=error('The source and target must be different channels.'))
            await self.set_field(ctx.guild.id, 'target_id', channel.id)
        await ctx.send(view=success(f'Video target set to {channel.mention}.'), allowed_mentions=discord.AllowedMentions.none())

    @config_panel.command(name='schedule')
    @commands.has_guild_permissions(administrator=True)
    async def schedule(self, ctx, count: int, seconds: int, randomize: bool = True):
        if not 1 <= count <= 100 or not 60 <= seconds <= 86400 or seconds / count < 30:
            return await ctx.send(view=error('Choose 1–100 posts per 60–86,400 seconds, at least 30 seconds apart.'))
        next_run = int(time.time() + max(30, seconds / count))
        await self.store.execute('INSERT INTO video_scrapers (guild_id,count,interval,randomize,next_run) VALUES (?,?,?,?,?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET count=excluded.count,interval=excluded.interval,randomize=excluded.randomize,next_run=excluded.next_run',
                         ctx.guild.id, count, seconds, int(randomize), next_run)
        await ctx.send(view=success('Video schedule updated.'))

    @config_panel.command(name='rename')
    @commands.has_guild_permissions(administrator=True)
    async def rename(self, ctx, *, prefix: str):
        prefix = SAFE_NAME.sub('_', prefix.strip()).strip('.')[:70]
        if not prefix:
            return await ctx.send(view=error('Choose a filename prefix.'))
        await self.set_field(ctx.guild.id, 'prefix', prefix)
        await ctx.send(view=success('Video filename prefix updated.'))

    @config_panel.command(name='embed')
    @commands.has_guild_permissions(administrator=True)
    async def embed(self, ctx, field: str = None, *, value: str = None):
        if field is None:
            panel_ = VideoScraperPanel(ctx, self)
            panel_.page = 'appearance'
            panel_.message = await ctx.send(view=await panel_.view(), allowed_mentions=discord.AllowedMentions.none())
            return
        if value is None:
            return await ctx.send(view=error('Provide a value for the chosen appearance field.'))
        field = field.lower()
        limits = {'title': 1000, 'description': 2000, 'footer': 500}
        if field == 'colour' or field == 'color':
            try:
                colour = int(value.lstrip('#'), 16)
                if not 0 <= colour <= 0xFFFFFF:
                    raise ValueError()
            except ValueError:
                return await ctx.send(view=error('Choose a hexadecimal colour such as `#ffffff`.'))
            await self.set_field(ctx.guild.id, 'colour', colour)
        elif field in limits and len(value) <= limits[field]:
            await self.set_field(ctx.guild.id, field, '' if value.lower() == 'clear' else value)
        else:
            return await ctx.send(view=error('Choose title, description, footer or colour within its length limit.'))
        await ctx.send(view=success('Video appearance updated.'))

    @config_panel.command(name='on')
    @commands.has_guild_permissions(administrator=True)
    async def on(self, ctx):
        cfg = await self.config(ctx.guild.id)
        sources = await self.store.fetchone('SELECT 1 FROM video_scraper_sources WHERE guild_id=?', ctx.guild.id)
        if not cfg[1] or not sources:
            return await ctx.send(view=error('Set a target and at least one source first.'))
        next_run = int(time.time()) + post_delay(cfg[2], cfg[3], cfg[4])
        await self.store.execute('INSERT INTO video_scrapers (guild_id,enabled,next_run) VALUES (?,1,?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET enabled=1,next_run=excluded.next_run', ctx.guild.id, next_run)
        try:
            result = await self.run_scraper(ctx.guild.id)
        except StoreUnavailable:
            raise
        except Exception:
            logging.exception('Initial video scraper run failed for guild %s', ctx.guild.id)
            result = None
        if result is None:
            detail = 'The first run could not start; check the target and sources.'
        else:
            detail = f'First run: {result[0]} posted, {result[1]} sources skipped or failed.'
        await ctx.send(view=success(f'Video scraper enabled. {detail} It cycles source history when it reaches the end.'))

    @config_panel.command(name='off')
    @commands.has_guild_permissions(administrator=True)
    async def off(self, ctx):
        await self.set_field(ctx.guild.id, 'enabled', 0)
        async with self.lock_for(ctx.guild.id):
            pass
        await ctx.send(view=success('Video scraper disabled.'))

    @config_panel.command(name='run')
    @commands.has_guild_permissions(administrator=True)
    async def run(self, ctx):
        result = await self.run_scraper(ctx.guild.id, force=True)
        if result is None:
            return await ctx.send(view=error('Set a target and source, or wait for the current run.'))
        pending = await self.store.fetchone('SELECT 1 FROM video_scraper_sources WHERE guild_id=? AND operator_id=0', ctx.guild.id)
        hint = ('\nPress **Verify Sources**; both you and the bot need access to those channels.' if pending else
                '\nCheck source access and permissions, and retry.' if result[1] else '')
        await ctx.send(view=box(ui.TextDisplay(f'Posted **{result[0]}** videos · skipped or failed **{result[1]}** sources.{hint}')))

    @config_panel.command(name='reset')
    @commands.has_guild_permissions(administrator=True)
    async def reset(self, ctx):
        async with self.lock_for(ctx.guild.id):
            await self.store.reset(ctx.guild.id)
        await ctx.send(view=success('Video scraper configuration reset.'))


async def setup(bot):
    await bot.add_cog(VideoScraper(bot))
