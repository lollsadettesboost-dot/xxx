"""Owner-controlled recording of messages from one bot in one channel."""
import asyncio
import io
import json
import logging
import time
import zipfile
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands

from utils import db
from utils.components import confirm_view
from utils.ui import error, success

LOG = logging.getLogger(__name__)
EVENT_LIMIT = 2000
JSON_LIMIT = 2_000_000
MEDIA_LIMIT = 4_000_000
FILE_LIMIT = 2_000_000
PENDING_LIMIT = 32
CDN_HOSTS = {'cdn.discordapp.com', 'media.discordapp.net'}
FIELDS = ('content', 'embeds', 'components', 'attachments', 'flags', 'edited_timestamp')


def snapshot(message):
    reference = getattr(message, 'reference', None)
    return {
        'id': str(message.id),
        'author_id': str(message.author.id),
        'channel_id': str(message.channel.id),
        'timestamp': message.created_at.isoformat(),
        'edited_timestamp': message.edited_at.isoformat() if message.edited_at else None,
        'content': message.content,
        'embeds': [item.to_dict() for item in message.embeds],
        'components': [item.to_dict() for item in message.components],
        'attachments': [item.to_dict() for item in message.attachments],
        'flags': message.flags.value,
        'reference_message_id': str(reference.message_id) if reference and reference.message_id else None,
    }


def cdn_urls(data):
    """Collect only Discord-served attachments and proxy media."""
    urls = []
    for attachment in data.get('attachments') or []:
        if isinstance(attachment, dict):
            urls.append(attachment.get('url'))
    for embed in data.get('embeds') or []:
        if not isinstance(embed, dict):
            continue
        for kind in ('image', 'thumbnail', 'video'):
            item = embed.get(kind)
            if isinstance(item, dict):
                urls.append(item.get('proxy_url'))
    # Components V2 also carry images/files; URLs are accepted only on Discord CDN hosts.
    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ('url', 'proxy_url') and isinstance(item, str):
                    urls.append(item)
                else:
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(data.get('components') or [])
    found = []
    for value in urls:
        if not isinstance(value, str) or len(value) > 4000:
            continue
        try:
            parsed = urlsplit(value)
            allowed = (parsed.scheme == 'https' and parsed.hostname in CDN_HOSTS and
                       not parsed.username and not parsed.password and parsed.port in (None, 443))
        except ValueError:
            allowed = False
        if allowed and value not in found:
            found.append(value)
        if len(found) >= 10:
            break
    return found


class Capture(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.media_semaphore = asyncio.Semaphore(3)
        self.pending = {}

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS capture_sessions (
          id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
          owner_id INTEGER NOT NULL, target_id INTEGER NOT NULL, started INTEGER NOT NULL,
          stopped INTEGER, active INTEGER NOT NULL DEFAULT 1, reason TEXT,
          event_count INTEGER NOT NULL DEFAULT 0, json_bytes INTEGER NOT NULL DEFAULT 0,
          media_bytes INTEGER NOT NULL DEFAULT 0, dropped_media INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS capture_active_channel ON capture_sessions(channel_id) WHERE active=1;
        CREATE TABLE IF NOT EXISTS capture_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, kind TEXT NOT NULL,
          message_id INTEGER, created INTEGER NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS capture_messages (
          session_id INTEGER NOT NULL, message_id INTEGER NOT NULL, snapshot TEXT NOT NULL,
          PRIMARY KEY(session_id, message_id)
        );
        CREATE TABLE IF NOT EXISTS capture_media (
          id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, url TEXT NOT NULL,
          content BLOB NOT NULL, UNIQUE(session_id, url)
        );
        ''')
        await db.conn.commit()

    async def cog_unload(self):
        tasks = list(self.pending.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if not await self.bot.is_owner(ctx.author):
            raise commands.NotOwner()
        return True

    @staticmethod
    def has_access(channel, member):
        if not member:
            return False
        perms = channel.permissions_for(member)
        return perms.view_channel and perms.read_message_history

    async def session(self, ctx, session_id=None):
        if session_id is None:
            return await db.fetchone('SELECT id,target_id,active,event_count,media_bytes,reason FROM capture_sessions '
                                     'WHERE guild_id=? AND channel_id=? AND owner_id=? ORDER BY id DESC LIMIT 1',
                                     ctx.guild.id, ctx.channel.id, ctx.author.id)
        return await db.fetchone('SELECT id,target_id,active,event_count,media_bytes,reason FROM capture_sessions '
                                 'WHERE guild_id=? AND channel_id=? AND owner_id=? AND id=?',
                                 ctx.guild.id, ctx.channel.id, ctx.author.id, session_id)

    @commands.group(name='capture', hidden=True, invoke_without_command=True, case_insensitive=True)
    async def capture(self, ctx):
        """Record public responses from one bot in this channel."""
        prefix = ctx.clean_prefix
        await ctx.send(view=success(f'`{prefix}capture start <bot ID>` · `{prefix}capture mark <command>`\n'
                                    f'`{prefix}capture status` · `{prefix}capture list` · `{prefix}capture stop` · '
                                    f'`{prefix}capture resume [ID]` · `{prefix}capture export [ID]` · `{prefix}capture delete [ID]`'))

    @capture.command(name='start')
    async def start(self, ctx, target: discord.Member):
        """Start a recording of this bot in the current channel."""
        if not target.bot:
            return await ctx.send(view=error('Choose a bot account.'))
        if target.id == self.bot.user.id:
            return await ctx.send(view=error('Choose another bot to avoid recording capture responses.'))
        if not self.has_access(ctx.channel, ctx.author) or not self.has_access(ctx.channel, ctx.guild.me):
            return await ctx.send(view=error('Both you and I need permission to view this channel and its history.'))
        async with self.lock:
            active = await db.fetchone('SELECT id FROM capture_sessions WHERE channel_id=? AND active=1', ctx.channel.id)
            if active:
                return await ctx.send(view=error(f'Capture #{active[0]} is already active in this channel.'))
            ident = await db.insert('INSERT INTO capture_sessions (guild_id,channel_id,owner_id,target_id,started) '
                                    'VALUES (?,?,?,?,?)', ctx.guild.id, ctx.channel.id, ctx.author.id, target.id, int(time.time()))
        await ctx.send(view=success(f'Capture **#{ident}** started for <@{target.id}> in this channel. '
                                    'Run the target commands yourself; use `capture mark` to label them.'),
                       allowed_mentions=discord.AllowedMentions.none())

    @capture.command(name='mark')
    async def mark(self, ctx, *, label: str):
        """Label the next events with a command or action."""
        label = label.strip()
        if not label or len(label) > 300:
            return await ctx.send(view=error('Enter a label between 1 and 300 characters.'))
        record = await self.session(ctx)
        if not record or not record[2]:
            return await ctx.send(view=error('Start or resume a capture in this channel first.'))
        if not await self.append(record[0], 'mark', None, {'label': label}):
            return await ctx.send(view=error('Capture stopped or its size limit was reached.'))
        await ctx.send(view=success('Capture marker saved.'))

    @capture.command(name='status')
    async def status(self, ctx, session_id: int = None):
        """Show the recording status in its channel."""
        record = await self.session(ctx, session_id)
        if not record:
            return await ctx.send(view=error('No matching capture in this channel.'))
        ident, target, active, count, media_bytes, reason = record
        state = 'recording' if active else f'stopped{f" ({reason})" if reason else ""}'
        await ctx.send(view=success(f'Capture **#{ident}** · bot `{target}` · {state}\n'
                                    f'**Events:** {count}/{EVENT_LIMIT} · **Media:** {media_bytes:,}/{MEDIA_LIMIT:,} bytes.'))

    @capture.command(name='list')
    async def list_sessions(self, ctx):
        """List recent recordings owned in this channel."""
        rows = await db.fetchall('SELECT id,target_id,active,event_count FROM capture_sessions '
                                 'WHERE guild_id=? AND channel_id=? AND owner_id=? ORDER BY id DESC LIMIT 10',
                                 ctx.guild.id, ctx.channel.id, ctx.author.id)
        if not rows:
            return await ctx.send(view=error('No captures in this channel.'))
        lines = [f'`#{ident}` · bot `{target}` · {"recording" if active else "stopped"} · {count} events'
                 for ident, target, active, count in rows]
        await ctx.send(view=success('### Captures\n' + '\n'.join(lines)))

    @capture.command(name='stop')
    async def stop(self, ctx):
        """Stop the active recording."""
        async with self.lock:
            record = await self.session(ctx)
            if not record or not record[2]:
                return await ctx.send(view=error('No active capture in this channel.'))
            await db.execute("UPDATE capture_sessions SET active=0, stopped=?, reason='stopped' WHERE id=? AND active=1",
                             int(time.time()), record[0])
        await ctx.send(view=success(f'Capture **#{record[0]}** stopped. Use `capture export` to receive it.'))

    @capture.command(name='resume')
    async def resume(self, ctx, session_id: int = None):
        """Resume a stopped recording in the same channel."""
        if not self.has_access(ctx.channel, ctx.author) or not self.has_access(ctx.channel, ctx.guild.me):
            return await ctx.send(view=error('Both you and I need permission to view this channel and its history.'))
        async with self.lock:
            record = await self.session(ctx, session_id)
            if not record:
                return await ctx.send(view=error('No matching capture in this channel.'))
            if record[2]:
                return await ctx.send(view=error('That capture is already recording.'))
            used = await db.fetchone('SELECT event_count,json_bytes FROM capture_sessions WHERE id=?', record[0])
            if used[0] >= EVENT_LIMIT or used[1] >= JSON_LIMIT:
                return await ctx.send(view=error('This capture is full. Start a new one.'))
            if await db.fetchone('SELECT 1 FROM capture_sessions WHERE channel_id=? AND active=1', ctx.channel.id):
                return await ctx.send(view=error('Another capture is already active in this channel.'))
            await db.execute('UPDATE capture_sessions SET active=1, stopped=NULL, reason=NULL WHERE id=?', record[0])
        await ctx.send(view=success(f'Capture **#{record[0]}** resumed.'))

    @capture.command(name='export')
    async def export(self, ctx, session_id: int = None):
        """Send a ZIP with this capture privately to its owner."""
        if not self.has_access(ctx.channel, ctx.author):
            return await ctx.send(view=error('You need access to this channel to export its capture.'))
        record = await self.session(ctx, session_id)
        if not record:
            return await ctx.send(view=error('No matching capture in this channel.'))
        if record[2]:
            return await ctx.send(view=error('Stop the capture before exporting, then resume it if needed.'))
        ident = record[0]
        tasks = [task for (session_id_, _), task in list(self.pending.items()) if session_id_ == ident]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if not self.has_access(ctx.channel, ctx.author):
            return await ctx.send(view=error('You need access to this channel to export its capture.'))
        archive = await self.archive(ident, require_stopped=True)
        if archive is None:
            return await ctx.send(view=error('Capture changed or resumed. Stop it and try again.'))
        try:
            await ctx.author.send(file=discord.File(archive, filename=f'capture-{ident}.zip'),
                                  allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send the ZIP by DM. Enable DMs and try again.'))
        await ctx.send(view=success(f'Capture **#{ident}** sent privately.'))

    @capture.command(name='delete')
    async def delete(self, ctx, session_id: int = None):
        """Delete a stopped capture after confirmation."""
        record = await self.session(ctx, session_id)
        if not record:
            return await ctx.send(view=error('No matching capture in this channel.'))
        if record[2]:
            return await ctx.send(view=error('Stop the capture before deleting it.'))
        ident = record[0]

        async def confirm(interaction):
            if (interaction.user.id != ctx.author.id or interaction.guild_id != ctx.guild.id or
                    interaction.channel_id != ctx.channel.id or not await self.bot.is_owner(interaction.user) or
                    not self.has_access(interaction.channel, interaction.user)):
                return await interaction.response.send_message('Only the capture owner can delete it here.', ephemeral=True)
            await interaction.response.defer(ephemeral=True)
            tasks = [task for (session_id_, _), task in list(self.pending.items()) if session_id_ == ident]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            async with self.lock:
                current = await self.session(ctx, ident)
                if not current or current[2]:
                    return await interaction.followup.send('Capture changed or resumed. Stop it and try again.', ephemeral=True)
                async with db.transaction() as conn:
                    for table in ('capture_events', 'capture_messages', 'capture_media'):
                        await conn.execute(f'DELETE FROM {table} WHERE session_id=?', (ident,))
                    await conn.execute('DELETE FROM capture_sessions WHERE id=?', (ident,))
            await interaction.followup.send('Capture deleted.', ephemeral=True)

        await ctx.send(view=confirm_view(ctx, f'Delete capture #{ident} and its saved media?', 'Delete', confirm))

    async def archive(self, ident, *, require_stopped=False):
        async with self.lock:
            info = await db.fetchone('SELECT guild_id,channel_id,target_id,started,stopped,active,reason,'
                                     'event_count,media_bytes,dropped_media FROM capture_sessions WHERE id=?', ident)
            if not info or (require_stopped and info[5]):
                return None
            events = await db.fetchall('SELECT id,kind,message_id,created,payload FROM capture_events '
                                       'WHERE session_id=? ORDER BY id', ident)
            media = await db.fetchall('SELECT id,url,content FROM capture_media WHERE session_id=? ORDER BY id', ident)
        names = ('guild_id', 'channel_id', 'target_id', 'started', 'stopped', 'active', 'reason',
                 'event_count', 'media_bytes', 'dropped_media')
        manifest = dict(zip(names, info))
        manifest.update(version=1, session_id=ident, scope='public messages visible to the bot',
                        limitations=['User interactions and private responses are not visible to this bot.',
                                     'Edits and deletions are recorded only for messages seen during capture.',
                                     'Only Discord CDN media is downloaded, within size limits.'])
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('manifest.json', json.dumps(manifest, indent=2))
            zf.writestr('events.json', json.dumps([
                {'sequence': eid, 'type': kind, 'message_id': str(mid) if mid else None,
                 'timestamp': timestamp, 'data': json.loads(payload)}
                for eid, kind, mid, timestamp, payload in events], ensure_ascii=False, indent=2))
            items = []
            for mid, url, data in media:
                ext = urlsplit(url).path.rsplit('.', 1)[-1].lower()
                ext = ext if ext.isascii() and ext.isalnum() and len(ext) <= 5 else 'bin'
                filename = f'media/{mid}.{ext}'
                zf.writestr(filename, data)
                items.append({'source_url': url, 'file': filename})
            zf.writestr('media.json', json.dumps(items, ensure_ascii=False, indent=2))
        output.seek(0)
        return output

    async def append(self, ident, kind, mid, data):
        encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
        size = len(encoded.encode('utf-8'))
        async with self.lock:
            async with db.transaction() as conn:
                async with conn.execute('SELECT active,event_count,json_bytes FROM capture_sessions WHERE id=?', (ident,)) as cursor:
                    row = await cursor.fetchone()
                if not row or not row[0]:
                    return False
                if row[1] >= EVENT_LIMIT or row[2] + size > JSON_LIMIT:
                    await conn.execute("UPDATE capture_sessions SET active=0,stopped=?,reason='limit reached' WHERE id=?",
                                       (int(time.time()), ident))
                    return False
                await conn.execute('INSERT INTO capture_events (session_id,kind,message_id,created,payload) VALUES (?,?,?,?,?)',
                                   (ident, kind, mid, int(time.time()), encoded))
                await conn.execute('UPDATE capture_sessions SET event_count=event_count+1,json_bytes=json_bytes+? WHERE id=?',
                                   (size, ident))
                if kind in ('create', 'update'):
                    await conn.execute('INSERT INTO capture_messages VALUES (?,?,?) ON CONFLICT(session_id,message_id) '
                                       'DO UPDATE SET snapshot=excluded.snapshot', (ident, mid, encoded))
                elif kind == 'delete':
                    await conn.execute('DELETE FROM capture_messages WHERE session_id=? AND message_id=?', (ident, mid))
        return True

    async def active_for(self, guild, channel):
        if not guild or not channel:
            return None
        record = await db.fetchone('SELECT id,owner_id,target_id FROM capture_sessions '
                                   'WHERE guild_id=? AND channel_id=? AND active=1', guild.id, channel.id)
        if not record:
            return None
        owner = guild.get_member(record[1])
        if not self.has_access(channel, owner) or not self.has_access(channel, guild.me):
            async with self.lock:
                await db.execute("UPDATE capture_sessions SET active=0,stopped=?,reason='channel access lost' WHERE id=?",
                                 int(time.time()), record[0])
            return None
        return record

    async def queue_media(self, ident, data):
        for url in cdn_urls(data):
            key = (ident, url)
            if key in self.pending:
                continue
            if len(self.pending) >= PENDING_LIMIT:
                await db.execute('UPDATE capture_sessions SET dropped_media=dropped_media+1 WHERE id=?', ident)
                continue
            task = asyncio.create_task(self.fetch_media(ident, url))
            self.pending[key] = task
            task.add_done_callback(lambda done, k=key: self.media_done(k, done))

    def media_done(self, key, task):
        self.pending.pop(key, None)
        if not task.cancelled() and task.exception():
            LOG.error('Capture media task failed for session %s: %s', key[0], type(task.exception()).__name__)

    async def fetch_media(self, ident, url):
        if url not in cdn_urls({'attachments': [{'url': url}]}):
            return
        try:
            async with self.media_semaphore:
                if await db.fetchone('SELECT 1 FROM capture_media WHERE session_id=? AND url=?', ident, url):
                    return
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
                    async with http.get(url, allow_redirects=False) as response:
                        if response.status != 200 or (response.content_length and response.content_length > FILE_LIMIT):
                            raise ValueError('media unavailable or too large')
                        data = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            data.extend(chunk)
                            if len(data) > FILE_LIMIT:
                                raise ValueError('media exceeds size limit')
                async with self.lock:
                    async with db.transaction() as conn:
                        cursor = await conn.execute(
                            'UPDATE capture_sessions SET media_bytes=media_bytes+? WHERE id=? AND media_bytes+?<=?',
                            (len(data), ident, len(data), MEDIA_LIMIT))
                        if cursor.rowcount != 1:
                            await conn.execute('UPDATE capture_sessions SET dropped_media=dropped_media+1 WHERE id=?', (ident,))
                            return
                        await conn.execute('INSERT INTO capture_media (session_id,url,content) VALUES (?,?,?)',
                                           (ident, url, bytes(data)))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            await db.execute('UPDATE capture_sessions SET dropped_media=dropped_media+1 WHERE id=?', ident)
            LOG.warning('Capture media could not be saved for session %s', ident)

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or not message.author.bot:
            return
        record = await self.active_for(message.guild, message.channel)
        if not record or message.author.id != record[2]:
            return
        data = snapshot(message)
        if await self.append(record[0], 'create', message.id, data):
            await self.queue_media(record[0], data)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        channel = guild.get_channel_or_thread(payload.channel_id) if guild else None
        record = await self.active_for(guild, channel)
        if not record:
            return
        prior = await db.fetchone('SELECT snapshot FROM capture_messages WHERE session_id=? AND message_id=?',
                                  record[0], payload.message_id)
        if not prior:
            return
        data = json.loads(prior[0])
        changed = {key: payload.data[key] for key in FIELDS if key in payload.data}
        if not changed:
            return
        data.update(changed)
        if await self.append(record[0], 'update', payload.message_id, data):
            await self.queue_media(record[0], data)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        channel = guild.get_channel_or_thread(payload.channel_id) if guild else None
        record = await self.active_for(guild, channel)
        if not record:
            return
        prior = await db.fetchone('SELECT 1 FROM capture_messages WHERE session_id=? AND message_id=?',
                                  record[0], payload.message_id)
        if prior:
            await self.append(record[0], 'delete', payload.message_id, {'id': str(payload.message_id)})

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        channel = guild.get_channel_or_thread(payload.channel_id) if guild else None
        record = await self.active_for(guild, channel)
        if not record:
            return
        for message_id in sorted(payload.message_ids):
            prior = await db.fetchone('SELECT 1 FROM capture_messages WHERE session_id=? AND message_id=?',
                                      record[0], message_id)
            if prior:
                await self.append(record[0], 'delete', message_id, {'id': str(message_id)})


async def setup(bot):
    await bot.add_cog(Capture(bot))
