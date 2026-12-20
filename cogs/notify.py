"""Owner-configured daily webhook broadcasts, preserving existing channel data."""
import asyncio
import datetime
import logging
import re
import secrets
import sqlite3
import weakref
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.banners import banner
from utils.components import AdminPanel, TextModal, button, header, panel, row
from utils.ui import box, error, sep, success

ROME = ZoneInfo('Europe/Rome')
TIME = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')
DURATION = re.compile(r'^(\d+)(d|w|mo)$')


def parse_duration(value, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    value = value.lower().strip()
    if value in ('forever', 'always', 'sempre', 'indefinite', '-'):
        return None
    match = DURATION.fullmatch(value)
    if match:
        days = int(match.group(1)) * {'d': 1, 'w': 7, 'mo': 30}[match.group(2)]
        if 1 <= days <= 36500:
            return int((now + datetime.timedelta(days=days)).timestamp())
        raise ValueError('Invalid duration.')
    try:
        date = datetime.date.fromisoformat(value)
        end = datetime.datetime.combine(date, datetime.time(23, 59, 59), datetime.timezone.utc)
        if end <= now:
            raise ValueError('Date must be in the future.')
        return int(end.timestamp())
    except (ValueError, OverflowError) as exc:
        raise ValueError('Invalid duration.') from exc


def clean_id(value):
    return re.sub(r'[`*_~\s]', '', value).lower()


class NotifyPanel(AdminPanel):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog

    async def allowed(self, interaction):
        if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                not await self.cog.bot.is_owner(interaction.user)):
            await interaction.response.send_message('This panel belongs to the bot owner.', ephemeral=True)
            return False
        return True

    async def view(self):
        async with self.cog.db_lock:
            async with self.cog.conn.execute('SELECT id,hour,minute,active FROM notify_jobs ORDER BY id LIMIT 10') as cursor:
                jobs = await cursor.fetchall()
        lines = '\n'.join(f'`{ident}` · {hour:02}:{minute:02} · {"On" if active else "Paused"}' for ident, hour, minute, active in jobs) or 'None.'
        text = ('### Notifications\n' + lines + '\n-# Times use Europe/Rome. Existing messages and other webhooks are preserved; mentions are off by default.')

        async def create(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                await self.run(i, self.cog.create.callback.__get__(self.cog), values[0].strip(), values[1].strip(), message=values[2])
            await interaction.response.send_modal(TextModal('Create Notification', [
                ('Time', '', False, True, 'HH:MM'), ('Duration', '', False, True, '7d, 2w or forever'),
                ('Message', '', True, True, '', 1800)], submit))

        async def add(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                if not values[1].strip().isdigit():
                    return await i.response.send_message('Enter a numeric channel ID.', ephemeral=True)
                await self.run(i, self.cog.add.callback.__get__(self.cog), values[0].strip(), int(values[1]))
            await interaction.response.send_modal(TextModal('Add Destination', [
                ('Notification ID', '', False, True), ('Channel ID', '', False, True)], submit))

        async def manage(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                job_id, action, value = values[0].strip(), values[1].strip().lower(), values[2].strip()
                callbacks = {'start': self.cog.start, 'stop': self.cog.stop, 'sync': self.cog.sync, 'delete': self.cog.delete}
                if action in callbacks:
                    return await self.run(i, callbacks[action].callback.__get__(self.cog), job_id)
                if action == 'mentions' and value.lower() in ('on', 'off'):
                    return await self.run(i, self.cog.mentions.callback.__get__(self.cog), job_id, value.lower() == 'on')
                if action in ('message', 'time', 'duration') and value:
                    return await self.run(i, self.cog.edit.callback.__get__(self.cog), job_id, action, value=value)
                await i.response.send_message('Choose start, stop, sync, delete, mentions, message, time or duration.', ephemeral=True)
            await interaction.response.send_modal(TextModal('Manage Notification', [
                ('Notification ID', '', False, True), ('Action', '', False, True, 'start, stop, sync, delete or edit'),
                ('Value', '', True, False, 'For mentions, message, time or duration', 1800)], submit))

        async def list_jobs(interaction):
            await self.run(interaction, self.cog.list_jobs.callback.__get__(self.cog))

        return panel(banner('liability'), header(self.ctx.guild, '> Configure scheduled notifications.'), sep(), ui.TextDisplay(text), sep(),
                     row(button('Create', create), button('Add Destination', add), button('Manage', manage), button('List', list_jobs)))


class Notify(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.conn = None
        self.session = None
        self.db_lock = asyncio.Lock()
        self.job_locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        self.conn = await db.open_connection()
        await self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS notify_jobs (id TEXT PRIMARY KEY, message TEXT NOT NULL,
            hour INTEGER NOT NULL, minute INTEGER NOT NULL, end_at INTEGER, active INTEGER NOT NULL DEFAULT 0,
            last_date TEXT, fires_date TEXT, fires_today INTEGER NOT NULL DEFAULT 0,
            mentions INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS notify_targets (job_id TEXT NOT NULL, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
            webhook_id INTEGER NOT NULL, token TEXT NOT NULL, ever_sent INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(job_id,guild_id));
        ''')
        async with self.conn.execute('PRAGMA table_info(notify_jobs)') as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        if 'mentions' not in columns:
            await self.conn.execute('ALTER TABLE notify_jobs ADD COLUMN mentions INTEGER NOT NULL DEFAULT 0')
        await self.conn.commit()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        self.notify_loop.start()

    async def cog_unload(self):
        task = self.notify_loop.get_task()
        self.notify_loop.cancel()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self.session:
            await self.session.close()
        if self.conn:
            await self.conn.close()

    def lock_for(self, job_id):
        return self.job_locks.setdefault(job_id, asyncio.Lock())

    @asynccontextmanager
    async def transaction(self):
        async with self.db_lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                yield
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def job(self, job_id):
        async with self.db_lock:
            async with self.conn.execute('SELECT id,message,hour,minute,end_at,active,last_date,fires_date,fires_today FROM notify_jobs WHERE id=?', (job_id,)) as cursor:
                return await cursor.fetchone()

    def webhook(self, webhook_id, token):
        return discord.Webhook.partial(webhook_id, token, session=self.session)

    async def send_target(self, job_id, target, text, mentions):
        guild_id, channel_id, hook_id, token, _ = target
        guild = self.bot.get_guild(guild_id)
        if not guild or not guild.get_channel(channel_id):
            return False
        try:
            await self.webhook(hook_id, token).send(view=box(ui.TextDisplay(text)),
                                                     allowed_mentions=discord.AllowedMentions(everyone=bool(mentions), roles=bool(mentions), users=bool(mentions), replied_user=False), wait=True)
        except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
            return False
        async with self.transaction():
            await self.conn.execute('UPDATE notify_targets SET ever_sent=1 WHERE job_id=? AND guild_id=? AND webhook_id=?',
                                    (job_id, guild_id, hook_id))
        return True

    async def fire(self, job_id, mode, now=None):
        """Reserve a fire before delivery so concurrent triggers share the daily cap."""
        if mode not in ('scheduled', 'start', 'sync'):
            raise ValueError('Invalid notification fire mode.')
        job_id = clean_id(job_id)
        async with self.lock_for(job_id):
            now = now or datetime.datetime.now(datetime.timezone.utc)
            local = now.astimezone(ROME)
            today = local.date().isoformat()
            async with self.transaction():
                async with self.conn.execute('SELECT message,hour,minute,end_at,active,last_date,fires_date,fires_today,mentions FROM notify_jobs WHERE id=?', (job_id,)) as cursor:
                    job = await cursor.fetchone()
                if not job:
                    return 'missing', 0, 0
                text, hour, minute, end_at, active, last_date, fires_date, fires_today, mentions = job
                if end_at is not None and end_at <= int(now.timestamp()):
                    await self.conn.execute('UPDATE notify_jobs SET active=0 WHERE id=?', (job_id,))
                    return 'expired', 0, 0
                if mode == 'scheduled' and (not active or last_date == today or (hour, minute) != (local.hour, local.minute)):
                    return 'not_due', 0, 0
                if mode == 'sync' and not active:
                    return 'paused', 0, 0
                async with self.conn.execute('SELECT guild_id,channel_id,webhook_id,token,ever_sent FROM notify_targets WHERE job_id=?', (job_id,)) as cursor:
                    targets = await cursor.fetchall()
                if mode == 'sync':
                    targets = [target for target in targets if not target[4]]
                if not targets:
                    return 'no_targets', 0, 0
                if mode == 'start':
                    await self.conn.execute('UPDATE notify_jobs SET active=1 WHERE id=?', (job_id,))
                used = fires_today if fires_date == today else 0
                if used >= 2:
                    return 'daily_limit', 0, 0
                await self.conn.execute('UPDATE notify_jobs SET fires_date=?, fires_today=?, last_date=? WHERE id=?', (today, used + 1, today, job_id))
            results = await asyncio.gather(*(self.send_target(job_id, target, text, mentions) for target in targets), return_exceptions=True)
            sent = sum(result is True for result in results)
            return 'sent', sent, len(targets) - sent

    @tasks.loop(seconds=30)
    async def notify_loop(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        try:
            async with self.db_lock:
                async with self.conn.execute('SELECT id FROM notify_jobs WHERE active=1') as cursor:
                    jobs = await cursor.fetchall()
        except sqlite3.OperationalError as exc:
            if not db.is_busy_error(exc):
                raise
            logging.warning('Notification database busy; scheduled jobs will be checked again.')
            return
        for (job_id,) in jobs:
            try:
                await self.fire(job_id, 'scheduled', now)
            except Exception:
                logging.exception('Notification job %s failed', job_id)

    @notify_loop.before_loop
    async def before_notify(self):
        await self.bot.wait_until_ready()

    @commands.group(name='notify', invoke_without_command=True, case_insensitive=True, hidden=True)
    @commands.guild_only()
    @commands.is_owner()
    async def notify(self, ctx):
        """Manage daily notifications sent through owned webhooks."""
        await ctx.send(view=await NotifyPanel(ctx, self).view(), allowed_mentions=discord.AllowedMentions.none())

    @notify.command(name='create')
    @commands.is_owner()
    async def create(self, ctx, clock: str, duration: str, *, message: str):
        match = TIME.fullmatch(clock)
        try:
            end_at = parse_duration(duration)
        except ValueError:
            return await ctx.send(view=error('Choose a duration like `7d`, `2w`, `1mo`, a future date or `forever`.'))
        if not match or not 1 <= len(message.strip()) <= 1800:
            return await ctx.send(view=error('Use `notify create HH:MM <duration> <message>` with a message up to 1800 characters.'))
        async with self.transaction():
            while True:
                job_id = secrets.token_hex(4)
                async with self.conn.execute('SELECT 1 FROM notify_jobs WHERE id=?', (job_id,)) as cursor:
                    if not await cursor.fetchone():
                        break
            await self.conn.execute('INSERT INTO notify_jobs (id,message,hour,minute,end_at) VALUES (?,?,?,?,?)',
                                    (job_id, message.strip(), int(match.group(1)), int(match.group(2)), end_at))
        await ctx.send(view=success(f'Notification `{job_id}` created paused. Add destinations, then start it.'))

    @notify.command(name='add')
    @commands.is_owner()
    async def add(self, ctx, job_id: str, channel_id: int):
        job_id = clean_id(job_id)
        channel = self.bot.get_channel(channel_id)
        guild = getattr(channel, 'guild', None)
        if not channel or not guild or not guild.me or not hasattr(channel, 'create_webhook'):
            return await ctx.send(view=error('Choose a text channel in a server where the bot is present.'))
        perms = channel.permissions_for(guild.me)
        if not perms.view_channel or not perms.manage_webhooks:
            return await ctx.send(view=error('I need View Channel and Manage Webhooks there.'))
        async with self.lock_for(job_id):
            if not await self.job(job_id):
                return await ctx.send(view=error('Notification not found.'))
            avatar = None
            if guild.icon:
                try:
                    avatar = await guild.icon.read()
                except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
                    pass
            name = re.sub(r'discord|clyde', 'server', guild.name, flags=re.I)[:80] or 'Notification'
            try:
                hook = await channel.create_webhook(name=name, avatar=avatar, reason=f'Notification configured by {ctx.author}')
            except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
                return await ctx.send(view=error('Could not confirm webhook creation. Check channel settings before retrying.'))
            if not hook.token:
                removed = False
                try:
                    await hook.delete(reason='Incomplete notification webhook')
                    removed = True
                except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
                    pass
                detail = '' if removed else ' Remove the new webhook in channel settings.'
                return await ctx.send(view=error('The new webhook did not provide a token.' + detail))
            try:
                async with self.transaction():
                    async with self.conn.execute('SELECT webhook_id,token FROM notify_targets WHERE job_id=? AND guild_id=?', (job_id, guild.id)) as cursor:
                        old = await cursor.fetchone()
                    await self.conn.execute('INSERT INTO notify_targets VALUES (?,?,?,?,?,0) '
                                            'ON CONFLICT(job_id,guild_id) DO UPDATE SET channel_id=excluded.channel_id,webhook_id=excluded.webhook_id,token=excluded.token,ever_sent=0',
                                            (job_id, guild.id, channel.id, hook.id, hook.token))
            except Exception:
                try:
                    await hook.delete(reason='Could not save notification target')
                except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
                    pass
                raise
            old_removed = True
            if old:
                try:
                    await self.webhook(old[0], old[1]).delete(reason='Notification destination changed')
                except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
                    old_removed = False
        if not old_removed:
            return await ctx.send(view=error('Destination saved, but the old notification webhook could not be removed. Delete it in its channel settings.'))
        await ctx.send(view=success('Notification destination saved. Existing messages and other webhooks were preserved.'))

    @notify.command(name='list')
    @commands.is_owner()
    async def list_jobs(self, ctx):
        async with self.db_lock:
            async with self.conn.execute('SELECT j.id,j.hour,j.minute,j.active,j.end_at,j.mentions,(SELECT COUNT(*) FROM notify_targets t WHERE t.job_id=j.id) FROM notify_jobs j ORDER BY j.id LIMIT 25') as cursor:
                rows = await cursor.fetchall()
        lines = [f'`{ident}` · {hour:02}:{minute:02} Europe/Rome · {"On" if active else "Paused"} · {count} targets · mentions {"on" if mentions else "off"} · {f"until <t:{end}:D>" if end else "no end"}' for ident, hour, minute, active, end, mentions, count in rows]
        await ctx.send(view=box(ui.TextDisplay('### Notifications\n' + ('\n'.join(lines) or 'None.'))))

    @notify.command(name='start')
    @commands.is_owner()
    async def start(self, ctx, job_id: str):
        status, sent, failed = await self.fire(job_id, 'start')
        if status == 'sent':
            return await ctx.send(view=success(f'Notification started: **{sent}** sent · **{failed}** failed.'))
        await ctx.send(view=error(f'Notification: {status.replace("_", " ")}.'))

    @notify.command(name='stop')
    @commands.is_owner()
    async def stop(self, ctx, job_id: str):
        job_id = clean_id(job_id)
        async with self.lock_for(job_id):
            async with self.transaction():
                async with self.conn.execute('UPDATE notify_jobs SET active=0 WHERE id=?', (job_id,)) as cursor:
                    changed = cursor.rowcount
        await ctx.send(view=success('Notification paused.') if changed else error('Notification not found.'))

    @notify.command(name='sync')
    @commands.is_owner()
    async def sync(self, ctx, job_id: str):
        status, sent, failed = await self.fire(job_id, 'sync')
        if status == 'sent':
            return await ctx.send(view=success(f'Synchronized **{sent}** destinations · **{failed}** failed.'))
        await ctx.send(view=error(f'Notification: {status.replace("_", " ")}.'))

    @notify.command(name='mentions')
    @commands.is_owner()
    async def mentions(self, ctx, job_id: str, enabled: bool):
        """Allow or suppress mentions in a notification's messages."""
        job_id = clean_id(job_id)
        async with self.lock_for(job_id):
            async with self.transaction():
                async with self.conn.execute('UPDATE notify_jobs SET mentions=? WHERE id=?', (int(enabled), job_id)) as cursor:
                    changed = cursor.rowcount
        await ctx.send(view=success(f'Notification mentions {"enabled" if enabled else "disabled"}.') if changed else error('Notification not found.'))

    @notify.command(name='edit')
    @commands.is_owner()
    async def edit(self, ctx, job_id: str, field: str, *, value: str):
        job_id, field = clean_id(job_id), field.lower()
        if field == 'message':
            if not 1 <= len(value.strip()) <= 1800:
                return await ctx.send(view=error('Choose a message up to 1800 characters.'))
            updates = ('message=?', (value.strip(),))
        elif field == 'time':
            match = TIME.fullmatch(value.strip())
            if not match:
                return await ctx.send(view=error('Choose a time in HH:MM format.'))
            updates = ('hour=?,minute=?', (int(match.group(1)), int(match.group(2))))
        elif field == 'duration':
            try:
                updates = ('end_at=?', (parse_duration(value),))
            except ValueError:
                return await ctx.send(view=error('Choose a valid future duration.'))
        else:
            return await ctx.send(view=error('Choose message, time or duration.'))
        async with self.lock_for(job_id):
            async with self.transaction():
                async with self.conn.execute('UPDATE notify_jobs SET ' + updates[0] + ' WHERE id=?', (*updates[1], job_id)) as cursor:
                    changed = cursor.rowcount
        await ctx.send(view=success('Notification updated.') if changed else error('Notification not found.'))

    @notify.command(name='delete')
    @commands.is_owner()
    async def delete(self, ctx, job_id: str):
        job_id = clean_id(job_id)
        async with self.lock_for(job_id):
            async with self.transaction():
                await self.conn.execute('DELETE FROM notify_targets WHERE job_id=?', (job_id,))
                async with self.conn.execute('DELETE FROM notify_jobs WHERE id=?', (job_id,)) as cursor:
                    changed = cursor.rowcount
        await ctx.send(view=success('Notification deleted. Its webhooks remain in their channels.') if changed else error('Notification not found.'))


async def setup(bot):
    await bot.add_cog(Notify(bot))
