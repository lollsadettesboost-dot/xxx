"""Owner-controlled recording of messages from one bot in one channel."""
import asyncio
import io
import json
import logging
import os
import re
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
EVENT_LIMIT = 3000
JSON_LIMIT = 3_000_000
MEDIA_LIMIT = 4_000_000
FILE_LIMIT = 4_000_000
PENDING_LIMIT = 256
RAW_QUEUE_LIMIT = 512
CDN_HOSTS = {'cdn.discordapp.com', 'media.discordapp.net'}
FIELDS = ('content', 'embeds', 'components', 'attachments', 'flags', 'edited_timestamp')
CUSTOM_EMOJI = re.compile(r'<(a?):([A-Za-z0-9_~]{1,64}):(\d{15,25})>')
MESSAGE_EVENT = re.compile(r'"t"\s*:\s*"MESSAGE_(?:CREATE|UPDATE|DELETE(?:_BULK)?|REACTION_(?:ADD|REMOVE))"')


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
    """Collect Discord-hosted message assets, including custom emoji images."""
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
    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ('url', 'proxy_url', 'icon_url', 'proxy_icon_url') and isinstance(item, str):
                    urls.append(item)
                if key == 'emoji' and isinstance(item, dict):
                    emoji_id = str(item.get('id') or '')
                    if emoji_id.isascii() and emoji_id.isdigit() and 15 <= len(emoji_id) <= 25:
                        urls.append(f'https://cdn.discordapp.com/emojis/{emoji_id}.{"gif" if item.get("animated") else "png"}')
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str):
            for animated, _name, emoji_id in CUSTOM_EMOJI.findall(value):
                urls.append(f'https://cdn.discordapp.com/emojis/{emoji_id}.{"gif" if animated else "png"}')
    visit(data)
    author = data.get('author')
    if isinstance(author, dict):
        author_id, avatar = str(author.get('id') or ''), author.get('avatar')
        if (author_id.isascii() and author_id.isdigit() and 15 <= len(author_id) <= 25 and
                isinstance(avatar, str) and re.fullmatch(r'(?:a_)?[A-Za-z0-9_]{1,64}', avatar)):
            urls.append(f'https://cdn.discordapp.com/avatars/{author_id}/{avatar}.{"gif" if avatar.startswith("a_") else "png"}')
    for sticker in data.get('sticker_items') or []:
        if isinstance(sticker, dict):
            sticker_id = str(sticker.get('id') or '')
            if sticker_id.isascii() and sticker_id.isdigit() and 15 <= len(sticker_id) <= 25:
                extension = {1: 'png', 2: 'png', 3: 'json', 4: 'gif'}.get(sticker.get('format_type'))
                if extension:
                    urls.append(f'https://cdn.discordapp.com/stickers/{sticker_id}.{extension}')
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
    return found


def emoji_references(data):
    found = {}

    def add(emoji_id, name, animated):
        emoji_id = str(emoji_id or '')
        if not emoji_id.isascii() or not emoji_id.isdigit() or not 15 <= len(emoji_id) <= 25:
            return
        entry = found.setdefault(emoji_id, {'names': set(), 'animated': False})
        if isinstance(name, str) and name:
            entry['names'].add(name)
        entry['animated'] |= bool(animated)

    def visit(value):
        if isinstance(value, dict):
            emoji = value.get('emoji')
            if isinstance(emoji, dict):
                add(emoji.get('id'), emoji.get('name'), emoji.get('animated'))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, str):
            for animated, name, emoji_id in CUSTOM_EMOJI.findall(value):
                add(emoji_id, name, bool(animated))
    visit(data)
    return found


def capture_timeline(events):
    """Associate replies exactly when possible; label timing-based matches as inferred."""
    commands_by_id, message_context, result = {}, {}, []
    last_command, last_marker = None, None
    for event in events:
        kind, data, timestamp = event['type'], event['data'], event['timestamp']
        metadata = data.get('_capture') if isinstance(data, dict) else None
        received_at_ms = metadata.get('received_at_ms') if isinstance(metadata, dict) else None
        if not isinstance(received_at_ms, int):
            received_at_ms = timestamp * 1000
        if kind == 'command':
            last_command = {'sequence': event['sequence'], 'message_id': event['message_id'],
                            'content': data.get('content', ''), 'received_at_ms': received_at_ms}
            commands_by_id[event['message_id']] = last_command
        elif kind == 'mark':
            last_marker = {'sequence': event['sequence'], 'label': data.get('label', '')}
        elif kind == 'evidence':
            result.append({'sequence': event['sequence'], 'type': kind, 'message_id': event['message_id'],
                           'association': 'owner_provided', 'description': data.get('description', '')})
        elif kind == 'create':
            reference = data.get('reference_message_id')
            linked = commands_by_id.get(str(reference)) if reference else None
            source = 'reply' if linked else None
            if (linked is None and not (isinstance(metadata, dict) and metadata.get('source') == 'rest_snapshot') and last_command and
                    0 <= received_at_ms - last_command['received_at_ms'] <= 60_000):
                linked, source = last_command, 'recent_command_inferred'
            if linked is None and last_marker:
                source = 'marker_inferred'
            context = {'association': source or 'unattributed',
                       'command_sequence': linked['sequence'] if linked else None,
                       'command': linked['content'] if linked else None,
                       'marker': last_marker['label'] if last_marker else None}
            message_context[event['message_id']] = context
        elif kind in ('update', 'delete', 'reaction_add', 'reaction_remove'):
            context = message_context.get(event['message_id'], {'association': 'unattributed'})
        else:
            continue
        if kind in ('create', 'update', 'delete', 'reaction_add', 'reaction_remove'):
            result.append({'sequence': event['sequence'], 'type': kind, 'message_id': event['message_id'],
                           'received_at_ms': metadata.get('received_at_ms') if isinstance(metadata, dict) else None,
                           **context})
    return result


class Capture(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.media_queue_lock = asyncio.Lock()
        self.media_semaphore = asyncio.Semaphore(3)
        self.pending = {}
        self.raw_mode = bool(getattr(bot, '_enable_debug_events', False))
        self.record_arguments = os.getenv('CAPTURE_RECORD_COMMAND_ARGUMENTS', '').strip().lower() in ('1', 'true', 'yes', 'on')
        if not self.raw_mode:
            LOG.warning('Raw capture unavailable; newer components may be omitted')
        self.active_channels = {}
        self.seen_messages = {}
        self.raw_queue = asyncio.Queue(maxsize=RAW_QUEUE_LIMIT)
        self.raw_worker = None
        self.overflow_tasks = set()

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
        CREATE INDEX IF NOT EXISTS capture_events_session_id ON capture_events(session_id, id);
        CREATE TABLE IF NOT EXISTS capture_messages (
          session_id INTEGER NOT NULL, message_id INTEGER NOT NULL, snapshot TEXT NOT NULL,
          PRIMARY KEY(session_id, message_id)
        );
        CREATE TABLE IF NOT EXISTS capture_media (
          id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, url TEXT NOT NULL,
          content BLOB NOT NULL, UNIQUE(session_id, url)
        );
        CREATE TABLE IF NOT EXISTS capture_media_failures (
          session_id INTEGER NOT NULL, url TEXT NOT NULL, reason TEXT NOT NULL,
          PRIMARY KEY(session_id, url)
        );
        CREATE TABLE IF NOT EXISTS capture_issues (
          id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL,
          kind TEXT NOT NULL, created INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS capture_issues_session_id ON capture_issues(session_id, id);
        ''')
        await db.conn.commit()
        async with db.transaction() as conn:
            async with conn.execute('PRAGMA table_info(capture_sessions)') as cursor:
                columns = {row[1] for row in await cursor.fetchall()}
            if 'command_prefix' not in columns:
                await conn.execute("ALTER TABLE capture_sessions ADD COLUMN command_prefix TEXT NOT NULL DEFAULT ','")
        rows = await db.fetchall('SELECT guild_id,channel_id,id,owner_id,target_id,command_prefix '
                                 'FROM capture_sessions WHERE active=1')
        self.active_channels = {(guild, channel): (ident, owner, target, prefix)
                                for guild, channel, ident, owner, target, prefix in rows}
        if rows:
            async with db.transaction() as conn:
                await conn.executemany('INSERT INTO capture_issues (session_id,kind,created) VALUES (?,?,?)',
                                       [(ident, 'capture resumed after restart; events may be missing', int(time.time()))
                                        for _guild, _channel, ident, _owner, _target, _prefix in rows])
        saved = await db.fetchall('SELECT session_id,message_id FROM capture_messages WHERE session_id IN '
                                  '(SELECT id FROM capture_sessions WHERE active=1)')
        for ident, message_id in saved:
            self.seen_messages.setdefault(ident, set()).add(message_id)
        if self.raw_mode:
            self.raw_worker = asyncio.create_task(self.process_raw_events())

    async def cog_unload(self):
        self.active_channels.clear()
        if self.raw_worker:
            await self.raw_queue.join()
            self.raw_worker.cancel()
            await asyncio.gather(self.raw_worker, return_exceptions=True)
        if self.overflow_tasks:
            await asyncio.gather(*self.overflow_tasks, return_exceptions=True)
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

    def forget_session(self, key, ident):
        if self.active_channels.get(key, (None,))[0] == ident:
            self.active_channels.pop(key, None)
        self.seen_messages.pop(ident, None)

    async def session(self, ctx, session_id=None):
        if session_id is None:
            return await db.fetchone('SELECT id,target_id,active,event_count,media_bytes,reason,json_bytes,command_prefix,dropped_media FROM capture_sessions '
                                     'WHERE guild_id=? AND channel_id=? AND owner_id=? ORDER BY id DESC LIMIT 1',
                                     ctx.guild.id, ctx.channel.id, ctx.author.id)
        return await db.fetchone('SELECT id,target_id,active,event_count,media_bytes,reason,json_bytes,command_prefix,dropped_media FROM capture_sessions '
                                 'WHERE guild_id=? AND channel_id=? AND owner_id=? AND id=?',
                                 ctx.guild.id, ctx.channel.id, ctx.author.id, session_id)

    @commands.group(name='capture', hidden=True, invoke_without_command=True, case_insensitive=True)
    async def capture(self, ctx):
        """Record public responses from one bot in this channel."""
        prefix = ctx.clean_prefix
        await ctx.send(view=success(f'`{prefix}capture start <bot ID> [target prefix]` · `{prefix}capture mark <command>`\n'
                                    f'`{prefix}capture status` · `{prefix}capture list` · `{prefix}capture stop` · '
                                    f'`{prefix}capture resume [ID]` · `{prefix}capture snapshot <message ID>` · '
                                    f'`{prefix}capture note <description>` · '
                                    f'`{prefix}capture export [ID]` · `{prefix}capture delete [ID]`'))

    @capture.command(name='start')
    async def start(self, ctx, target: discord.Member, prefix: str = None):
        """Start a recording of this bot in the current channel."""
        if not target.bot:
            return await ctx.send(view=error('Choose a bot account.'))
        if target.id == self.bot.user.id:
            return await ctx.send(view=error('Choose another bot to avoid recording capture responses.'))
        prefix = prefix if prefix is not None else ctx.clean_prefix
        if not prefix or len(prefix) > 32 or any(char.isspace() for char in prefix):
            return await ctx.send(view=error('Choose a target command prefix of up to 32 characters without spaces.'))
        if not self.has_access(ctx.channel, ctx.author) or not self.has_access(ctx.channel, ctx.guild.me):
            return await ctx.send(view=error('Both you and I need permission to view this channel and its history.'))
        async with self.lock:
            active = await db.fetchone('SELECT id FROM capture_sessions WHERE channel_id=? AND active=1', ctx.channel.id)
            if active:
                return await ctx.send(view=error(f'Capture #{active[0]} is already active in this channel.'))
            ident = await db.insert('INSERT INTO capture_sessions (guild_id,channel_id,owner_id,target_id,started,command_prefix) '
                                    'VALUES (?,?,?,?,?,?)', ctx.guild.id, ctx.channel.id, ctx.author.id, target.id,
                                    int(time.time()), prefix)
            self.active_channels[(ctx.guild.id, ctx.channel.id)] = (ident, ctx.author.id, target.id, prefix)
            self.seen_messages[ident] = set()
        await ctx.send(view=success(f'Capture **#{ident}** started for <@{target.id}> in this channel. '
                                    f'Your commands starting with `{discord.utils.escape_markdown(prefix)}` are recorded; '
                                    'use `capture mark` to label other actions.'),
                       allowed_mentions=discord.AllowedMentions.none())

    @capture.command(name='mark')
    async def mark(self, ctx, *, label: str):
        """Label the next events with a command or action."""
        label = label.strip()
        if not label or len(label) > 300:
            return await ctx.send(view=error('Enter a label between 1 and 300 characters.'))
        if self.raw_mode:
            await self.raw_queue.join()
        record = await self.session(ctx)
        if not record or not record[2]:
            return await ctx.send(view=error('Start or resume a capture in this channel first.'))
        if not await self.append(record[0], 'mark', None, {'label': label}):
            return await ctx.send(view=error('Capture stopped or its size limit was reached.'))
        await ctx.send(view=success('Capture marker saved.'))

    @capture.command(name='note')
    async def note(self, ctx, *, description: str):
        """Attach a screenshot and description of an interaction visible to you."""
        description = description.strip()
        attachments = list(getattr(ctx.message, 'attachments', []))
        if not description or len(description) > 1500:
            return await ctx.send(view=error('Enter a description between 1 and 1500 characters.'))
        if len(attachments) > 10:
            return await ctx.send(view=error('Attach no more than 10 files.'))
        if not self.has_access(ctx.channel, ctx.author) or not self.has_access(ctx.channel, ctx.guild.me):
            return await ctx.send(view=error('Both you and I need permission to view this channel and its history.'))
        if self.raw_mode:
            await self.raw_queue.join()
        record = await self.session(ctx)
        if not record or not record[2]:
            return await ctx.send(view=error('Start or resume a capture in this channel first.'))
        data = {'description': description, 'attachments': [item.to_dict() for item in attachments],
                '_capture': {'source': 'owner_provided', 'received_at_ms': time.time_ns() // 1_000_000}}
        if not await self.append(record[0], 'evidence', ctx.message.id, data):
            return await ctx.send(view=error('Capture stopped or its size limit was reached.'))
        await self.queue_media(record[0], data)
        await ctx.send(view=success('Note saved. Attached files will be included when available.'))

    @capture.command(name='status')
    async def status(self, ctx, session_id: int = None):
        """Show the recording status in its channel."""
        record = await self.session(ctx, session_id)
        if not record:
            return await ctx.send(view=error('No matching capture in this channel.'))
        ident, target, active, count, media_bytes, reason, json_bytes, prefix, dropped = record
        state = 'recording' if active else f'stopped{f" ({reason})" if reason else ""}'
        await ctx.send(view=success(f'Capture **#{ident}** · bot `{target}` · {state}\n'
                                    f'**Events:** {count}/{EVENT_LIMIT} · **JSON:** {json_bytes:,}/{JSON_LIMIT:,} bytes\n'
                                    f'**Media:** {media_bytes:,}/{MEDIA_LIMIT:,} bytes · **Failed media attempts:** {dropped}\n'
                                    f'**Command prefix:** `{discord.utils.escape_markdown(prefix)}` · '
                                    f'**Message source:** {"raw gateway" if self.raw_mode else "normalized"}.'))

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
        record = await self.session(ctx)
        if not record or not record[2]:
            return await ctx.send(view=error('No active capture in this channel.'))
        key = (ctx.guild.id, ctx.channel.id)
        cached = self.active_channels.pop(key, None)
        try:
            if self.raw_mode:
                await self.raw_queue.join()
            async with self.lock:
                current = await self.session(ctx, record[0])
                if not current or not current[2]:
                    return await ctx.send(view=error('No active capture in this channel.'))
                await db.execute("UPDATE capture_sessions SET active=0, stopped=?, reason='stopped' WHERE id=? AND active=1",
                                 int(time.time()), record[0])
                self.seen_messages.pop(record[0], None)
        except BaseException:
            if cached:
                self.active_channels.setdefault(key, cached)
            raise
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
            if record[5] == 'limit reached' or used[0] >= EVENT_LIMIT or used[1] >= JSON_LIMIT:
                return await ctx.send(view=error('This capture is full. Start a new one.'))
            if await db.fetchone('SELECT 1 FROM capture_sessions WHERE channel_id=? AND active=1', ctx.channel.id):
                return await ctx.send(view=error('Another capture is already active in this channel.'))
            await db.execute('UPDATE capture_sessions SET active=1, stopped=NULL, reason=NULL WHERE id=?', record[0])
            row = await db.fetchone('SELECT owner_id,target_id,command_prefix FROM capture_sessions WHERE id=?', record[0])
            self.active_channels[(ctx.guild.id, ctx.channel.id)] = (record[0], *row)
            saved = await db.fetchall('SELECT message_id FROM capture_messages WHERE session_id=?', record[0])
            self.seen_messages[record[0]] = {message_id for (message_id,) in saved}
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
        await self.backfill_media(ident)
        await self.retry_media(ident)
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
        missing = (await db.fetchone('SELECT COUNT(*) FROM capture_media_failures WHERE session_id=?', ident))[0]
        issues = (await db.fetchone('SELECT COUNT(*) FROM capture_issues WHERE session_id=?', ident))[0]
        note = (f' **{missing}** media files are missing; see `missing-media.json`.' if missing else '')
        if issues:
            note += ' Recording was interrupted; see `manifest.json`.'
        await ctx.send(view=success(f'Capture **#{ident}** sent privately.{note}'))

    @capture.command(name='snapshot')
    async def capture_snapshot(self, ctx, message: str):
        """Save the current public state of a target message from this channel."""
        if not self.raw_mode or not self.raw_worker:
            return await ctx.send(view=error('Raw capture is unavailable; restart the bot and try again.'))
        if not self.has_access(ctx.channel, ctx.author) or not self.has_access(ctx.channel, ctx.guild.me):
            return await ctx.send(view=error('Both you and I need permission to view this channel and its history.'))
        record = await self.session(ctx)
        if not record or not record[2]:
            return await ctx.send(view=error('Start or resume a capture in this channel first.'))
        value = message.strip()
        link = re.fullmatch(r'https://(?:discord\.com|discordapp\.com)/channels/(\d{15,25})/(\d{15,25})/(\d{15,25})', value)
        if link:
            if int(link.group(1)) != ctx.guild.id or int(link.group(2)) != ctx.channel.id:
                return await ctx.send(view=error('Choose a message from this channel.'))
            value = link.group(3)
        if not re.fullmatch(r'\d{15,25}', value):
            return await ctx.send(view=error('Provide a message ID or a link from this channel.'))
        message_id = int(value)
        if message_id > 2**63 - 1:
            return await ctx.send(view=error('Provide a valid message ID.'))
        prior = await db.fetchone('SELECT snapshot FROM capture_messages WHERE session_id=? AND message_id=?',
                                  record[0], message_id)
        try:
            data = await asyncio.wait_for(self.bot.http.get_message(ctx.channel.id, message_id), timeout=10)
        except (discord.DiscordException, aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return await ctx.send(view=error('I could not fetch that message from this channel.'))
        author = data.get('author') if isinstance(data, dict) else None
        if (not isinstance(author, dict) or str(author.get('id')) != str(record[1]) or
                str(data.get('id')) != value or str(data.get('channel_id')) != str(ctx.channel.id)):
            return await ctx.send(view=error('That message is not from the selected bot in this channel.'))
        current = await self.session(ctx, record[0])
        if (not current or not current[2] or not self.has_access(ctx.channel, ctx.author) or
                not self.has_access(ctx.channel, ctx.guild.me)):
            return await ctx.send(view=error('Capture or channel access changed; try again.'))
        key, ident = (ctx.guild.id, ctx.channel.id), record[0]
        if self.active_channels.get(key, (None,))[0] != ident:
            return await ctx.send(view=error('Capture changed; try again.'))
        seen = self.seen_messages.setdefault(ident, set())
        was_seen = message_id in seen
        seen.add(message_id)
        future = asyncio.get_running_loop().create_future()
        try:
            self.raw_queue.put_nowait((key, ident, 'MESSAGE_SNAPSHOT',
                                       {'payload': data, 'baseline': prior[0] if prior else None},
                                       time.time_ns() // 1_000_000, future))
        except asyncio.QueueFull:
            if not was_seen:
                seen.discard(message_id)
            return await ctx.send(view=error('Capture is busy; try the snapshot again.'))
        try:
            result = await asyncio.wait_for(future, timeout=15)
        except asyncio.TimeoutError:
            return await ctx.send(view=error('The snapshot is still processing; check the capture before retrying.'))
        if result == 'changed':
            return await ctx.send(view=error('The message changed while fetching; its newer state was kept.'))
        if result != 'saved':
            return await ctx.send(view=error('The snapshot could not be saved; check the capture status.'))
        await ctx.send(view=success('Current message state saved. Earlier states cannot be recovered this way.'))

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
                    for table in ('capture_events', 'capture_messages', 'capture_media', 'capture_media_failures', 'capture_issues'):
                        await conn.execute(f'DELETE FROM {table} WHERE session_id=?', (ident,))
                    await conn.execute('DELETE FROM capture_sessions WHERE id=?', (ident,))
                self.seen_messages.pop(ident, None)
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
            failures = await db.fetchall('SELECT url,reason FROM capture_media_failures WHERE session_id=? ORDER BY url', ident)
            issues = await db.fetchall('SELECT kind,created FROM capture_issues WHERE session_id=? ORDER BY id', ident)
        names = ('guild_id', 'channel_id', 'target_id', 'started', 'stopped', 'active', 'reason',
                 'event_count', 'media_bytes', 'dropped_media')
        manifest = dict(zip(names, info))
        manifest.update(version=1, capture_details_version=2, session_id=ident,
                        scope='target bot public messages, owner commands and owner-provided evidence in this channel',
                        issues=[{'kind': kind, 'timestamp': timestamp} for kind, timestamp in issues],
                        missing_assets=len(failures),
                        limitations=['Button and menu interactions and private responses to other users are not visible to this bot.',
                                     'Only the capture owner’s reactions to captured bot messages are recorded.',
                                     'Edits and deletions are recorded only for messages seen during capture.',
                                     'Connections based on recent commands or markers are inferred.',
                                     'Only Discord CDN media is downloaded, within size limits.',
                                     'Empty messages may be normal or may indicate unavailable message content.',
                                     'REST snapshots record the current state, not earlier message states.',
                                     'Evidence notes and attachments are supplied by the owner; their contents are not verified.',
                                     'Embedded referenced messages from other participants are excluded.'])
        records = [{'sequence': eid, 'type': kind, 'message_id': str(mid) if mid else None,
                    'timestamp': timestamp, 'data': json.loads(payload)}
                   for eid, kind, mid, timestamp, payload in events]
        creates = [event for event in records if event['type'] == 'create']
        manifest['gateway_creates'] = sum(event['data'].get('_capture', {}).get('source') == 'gateway' for event in creates)
        manifest['rest_snapshot_creates'] = sum(event['data'].get('_capture', {}).get('source') == 'rest_snapshot' for event in creates)
        manifest['normalized_or_legacy_creates'] = len(creates) - manifest['gateway_creates'] - manifest['rest_snapshot_creates']
        manifest['empty_creates'] = sum(not any(event['data'].get(name) for name in
                                                ('content', 'embeds', 'components', 'attachments', 'sticker_items'))
                                        for event in creates)
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('manifest.json', json.dumps(manifest, indent=2))
            zf.writestr('events.json', json.dumps(records, ensure_ascii=False, indent=2))
            zf.writestr('timeline.json', json.dumps(capture_timeline(records), ensure_ascii=False, indent=2))
            items = []
            saved = {}
            for mid, url, data in media:
                ext = urlsplit(url).path.rsplit('.', 1)[-1].lower()
                ext = ext if ext.isascii() and ext.isalnum() and len(ext) <= 5 else 'bin'
                filename = f'media/{mid}.{ext}'
                zf.writestr(filename, data)
                items.append({'source_url': url, 'file': filename})
                saved[url] = filename
            zf.writestr('media.json', json.dumps(items, ensure_ascii=False, indent=2))
            zf.writestr('missing-media.json', json.dumps([{'source_url': url, 'reason': reason}
                                                         for url, reason in failures], ensure_ascii=False, indent=2))
            emojis = {}
            for event in records:
                if event['type'] not in ('command', 'create', 'update', 'reaction_add', 'reaction_remove', 'evidence'):
                    continue
                for emoji_id, value in emoji_references(event['data']).items():
                    entry = emojis.setdefault(emoji_id, {'names': set(), 'animated': False, 'sequences': []})
                    entry['names'].update(value['names'])
                    entry['animated'] |= value['animated']
                    entry['sequences'].append(event['sequence'])
            failed = dict(failures)
            emoji_index = []
            for emoji_id, value in sorted(emojis.items()):
                url = f'https://cdn.discordapp.com/emojis/{emoji_id}.{"gif" if value["animated"] else "png"}'
                emoji_index.append({'id': emoji_id, 'names': sorted(value['names']), 'animated': value['animated'],
                                    'file': saved.get(url), 'reason': failed.get(url, 'not recorded') if url not in saved else None,
                                    'sequences': value['sequences']})
            zf.writestr('emojis.json', json.dumps(emoji_index, ensure_ascii=False, indent=2))
        output.seek(0)
        return output

    async def append(self, ident, kind, mid, data):
        encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
        size = len(encoded.encode('utf-8'))
        stopped = None
        async with self.lock:
            async with db.transaction() as conn:
                async with conn.execute('SELECT active,event_count,json_bytes,guild_id,channel_id FROM capture_sessions WHERE id=?', (ident,)) as cursor:
                    row = await cursor.fetchone()
                if not row or not row[0]:
                    return False
                if row[1] >= EVENT_LIMIT or row[2] + size > JSON_LIMIT:
                    now = int(time.time())
                    await conn.execute("UPDATE capture_sessions SET active=0,stopped=?,reason='limit reached' WHERE id=?",
                                       (now, ident))
                    await conn.execute('INSERT INTO capture_issues (session_id,kind,created) VALUES (?,?,?)',
                                       (ident, 'capture limit reached; last event was not recorded', now))
                    stopped = (row[3], row[4])
                else:
                    await conn.execute('INSERT INTO capture_events (session_id,kind,message_id,created,payload) VALUES (?,?,?,?,?)',
                                       (ident, kind, mid, int(time.time()), encoded))
                    await conn.execute('UPDATE capture_sessions SET event_count=event_count+1,json_bytes=json_bytes+? WHERE id=?',
                                       (size, ident))
                    if kind in ('create', 'update'):
                        await conn.execute('INSERT INTO capture_messages VALUES (?,?,?) ON CONFLICT(session_id,message_id) '
                                           'DO UPDATE SET snapshot=excluded.snapshot', (ident, mid, encoded))
                    elif kind == 'delete':
                        await conn.execute('DELETE FROM capture_messages WHERE session_id=? AND message_id=?', (ident, mid))
        if stopped:
            self.forget_session(stopped, ident)
            guild = self.bot.get_guild(stopped[0])
            channel = guild.get_channel_or_thread(stopped[1]) if guild else None
            if channel and callable(getattr(channel, 'send', None)):
                try:
                    await channel.send(f'Capture #{ident} stopped: its storage limit was reached and the last event was not saved. Start a new capture.',
                                       allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    LOG.warning('Could not notify channel that capture %s reached its limit', ident)
            return False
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
            key = (guild.id, channel.id)
            self.forget_session(key, record[0])
            async with self.lock:
                await db.execute("UPDATE capture_sessions SET active=0,stopped=?,reason='channel access lost' WHERE id=?",
                                 int(time.time()), record[0])
            return None
        return record

    async def queue_media(self, ident, data, *, retry=False):
        async with self.media_queue_lock:
            for url in cdn_urls(data):
                key = (ident, url)
                if key in self.pending or await db.fetchone('SELECT 1 FROM capture_media WHERE session_id=? AND url=?', ident, url):
                    continue
                failure = await db.fetchone('SELECT reason FROM capture_media_failures WHERE session_id=? AND url=?', ident, url)
                if failure and failure[0] != 'pending' and not retry:
                    continue
                if len(self.pending) >= PENDING_LIMIT:
                    await self.media_failed(ident, url, 'download queue full')
                    continue
                await db.execute('INSERT INTO capture_media_failures (session_id,url,reason) VALUES (?,?,?) '
                                 'ON CONFLICT(session_id,url) DO UPDATE SET reason=excluded.reason', ident, url, 'pending')
                task = asyncio.create_task(self.fetch_media(ident, url))
                self.pending[key] = task
                task.add_done_callback(lambda done, k=key: self.media_done(k, done))

    async def retry_media(self, ident):
        """Retry interrupted or transient failures once before a private export."""
        rows = await db.fetchall('SELECT url FROM capture_media_failures WHERE session_id=? '
                                 "AND reason NOT IN ('file size limit','session media limit') "
                                 "AND reason NOT LIKE 'HTTP 429%' ORDER BY url", ident)
        for offset in range(0, len(rows), PENDING_LIMIT):
            await self.queue_media(ident, {'attachments': [{'url': row[0]} for row in rows[offset:offset + PENDING_LIMIT]]}, retry=True)
            tasks = [task for (session_id, _), task in list(self.pending.items()) if session_id == ident]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def backfill_media(self, ident):
        """Find assets in existing events, including sessions recorded by earlier versions."""
        rows = await db.fetchall('SELECT payload FROM capture_events WHERE session_id=? '
                                 "AND kind IN ('command','create','update','reaction_add','reaction_remove','evidence') ORDER BY id", ident)
        urls = set()
        for (payload,) in rows:
            urls.update(cdn_urls(json.loads(payload)))
        ordered = sorted(urls, key=lambda url: (0 if '/emojis/' in urlsplit(url).path else 1, url))
        await self.queue_media(ident, {'attachments': [{'url': url} for url in ordered]})

    def media_done(self, key, task):
        self.pending.pop(key, None)
        if not task.cancelled() and task.exception():
            LOG.error('Capture media task failed for session %s: %s', key[0], type(task.exception()).__name__)

    async def media_failed(self, ident, url, reason):
        async with self.lock:
            async with db.transaction() as conn:
                await conn.execute('INSERT INTO capture_media_failures (session_id,url,reason) VALUES (?,?,?) '
                                   'ON CONFLICT(session_id,url) DO UPDATE SET reason=excluded.reason', (ident, url, reason))
                await conn.execute('UPDATE capture_sessions SET dropped_media=dropped_media+1 WHERE id=?', (ident,))

    async def fetch_media(self, ident, url):
        if url not in cdn_urls({'attachments': [{'url': url}]}):
            return
        try:
            async with self.media_semaphore:
                if await db.fetchone('SELECT 1 FROM capture_media WHERE session_id=? AND url=?', ident, url):
                    return
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
                    async with http.get(url, allow_redirects=False) as response:
                        if response.status != 200:
                            raise ValueError(f'HTTP {response.status}')
                        if response.content_length and response.content_length > FILE_LIMIT:
                            raise ValueError('file size limit')
                        data = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            data.extend(chunk)
                            if len(data) > FILE_LIMIT:
                                raise ValueError('file size limit')
                async with self.lock:
                    async with db.transaction() as conn:
                        cursor = await conn.execute(
                            'UPDATE capture_sessions SET media_bytes=media_bytes+? WHERE id=? AND media_bytes+?<=?',
                            (len(data), ident, len(data), MEDIA_LIMIT))
                        if cursor.rowcount != 1:
                            await conn.execute('UPDATE capture_sessions SET dropped_media=dropped_media+1 WHERE id=?', (ident,))
                            await conn.execute('INSERT INTO capture_media_failures (session_id,url,reason) VALUES (?,?,?) '
                                               'ON CONFLICT(session_id,url) DO UPDATE SET reason=excluded.reason',
                                               (ident, url, 'session media limit'))
                            return
                        await conn.execute('INSERT INTO capture_media (session_id,url,content) VALUES (?,?,?)',
                                           (ident, url, bytes(data)))
                        await conn.execute('DELETE FROM capture_media_failures WHERE session_id=? AND url=?', (ident, url))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else 'network error or timeout'
            await self.media_failed(ident, url, reason)
            LOG.warning('Capture media could not be saved for session %s', ident)

    @staticmethod
    def is_owner_command(content, prefix):
        if not isinstance(content, str) or not content.startswith(prefix):
            return False
        command = content[len(prefix):].strip().split(maxsplit=1)
        # Developer commands can contain host credentials; use a manual marker for target commands with these names.
        return bool(command) and command[0].casefold() not in {'capture', 'dev', 'devjsk'}

    def command_content(self, content, prefix):
        if self.record_arguments:
            return content
        return prefix + content[len(prefix):].strip().split(maxsplit=1)[0]

    @commands.Cog.listener()
    async def on_socket_raw_receive(self, raw):
        """Queue scoped gateway events in arrival order before library conversion."""
        if not self.raw_mode or not self.active_channels:
            return
        try:
            if isinstance(raw, bytes):
                raw = raw.decode('utf-8')
            if isinstance(raw, str):
                if not MESSAGE_EVENT.search(raw):
                    return
                packet = json.loads(raw)
            elif isinstance(raw, dict):
                packet = raw
            else:
                return
            if not isinstance(packet, dict):
                return
            kind, data = packet.get('t'), packet.get('d')
            if kind not in ('MESSAGE_CREATE', 'MESSAGE_UPDATE', 'MESSAGE_DELETE', 'MESSAGE_DELETE_BULK',
                            'MESSAGE_REACTION_ADD', 'MESSAGE_REACTION_REMOVE') or not isinstance(data, dict):
                return
            guild_id, channel_id = int(data['guild_id']), int(data['channel_id'])
            key = (guild_id, channel_id)
            record = self.active_channels.get(key)
            if not record:
                return
            ident, owner_id, target_id, prefix = record
            seen = self.seen_messages.setdefault(ident, set())
            if kind == 'MESSAGE_CREATE':
                message_id = int(data['id'])
                author = data.get('author') or {}
                author_id = int(author.get('id', 0)) if isinstance(author, dict) else 0
                if author_id == target_id:
                    if message_id in seen:
                        return
                    seen.add(message_id)
                elif author_id != owner_id or not self.is_owner_command(data.get('content'), prefix):
                    return
                else:
                    data = {**data, 'content': self.command_content(data['content'], prefix)}
            elif kind in ('MESSAGE_REACTION_ADD', 'MESSAGE_REACTION_REMOVE'):
                if int(data.get('user_id', 0)) != owner_id or int(data.get('message_id', 0)) not in seen:
                    return
                data = {'guild_id': str(guild_id), 'channel_id': str(channel_id),
                        'message_id': str(data['message_id']), 'user_id': str(owner_id), 'emoji': data.get('emoji')}
            elif kind == 'MESSAGE_DELETE_BULK':
                ids = [str(int(mid)) for mid in data.get('ids', []) if int(mid) in seen]
                if not ids:
                    return
                data = {'guild_id': str(guild_id), 'channel_id': str(channel_id), 'ids': ids}
                seen.difference_update(int(mid) for mid in ids)
            else:
                message_id = int(data['id'])
                if message_id not in seen:
                    return
                if kind == 'MESSAGE_DELETE':
                    seen.discard(message_id)
            self.raw_queue.put_nowait((key, ident, kind, data, time.time_ns() // 1_000_000, None))
        except asyncio.QueueFull:
            self.forget_session(key, ident)
            task = asyncio.create_task(self.stop_for_issue(ident, 'gateway backlog overflow'))
            self.overflow_tasks.add(task)
            task.add_done_callback(self.issue_done)
        except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return

    async def stop_for_issue(self, ident, reason):
        async with self.lock:
            async with db.transaction() as conn:
                await conn.execute('INSERT INTO capture_issues (session_id,kind,created) VALUES (?,?,?)',
                                   (ident, reason, int(time.time())))
                await conn.execute('UPDATE capture_sessions SET active=0,stopped=?,reason=? WHERE id=? AND active=1',
                                   (int(time.time()), reason, ident))

    @commands.Cog.listener()
    async def on_disconnect(self):
        identities = {record[0] for record in self.active_channels.values()}
        if identities:
            async with self.lock:
                async with db.transaction() as conn:
                    for ident in identities:
                        await conn.execute('INSERT INTO capture_issues (session_id,kind,created) '
                                           'SELECT id,?,? FROM capture_sessions WHERE id=? AND active=1',
                                           ('gateway disconnected; events may be missing', int(time.time()), ident))

    def issue_done(self, task):
        self.overflow_tasks.discard(task)
        if not task.cancelled() and task.exception():
            LOG.error('Could not save capture interruption: %s', type(task.exception()).__name__)

    async def process_raw_events(self):
        while True:
            key, ident, kind, data, received_at_ms, future = await self.raw_queue.get()
            try:
                result = await self.process_raw_event(key, ident, kind, data, received_at_ms)
                if future and not future.done():
                    future.set_result(result or 'error')
            except Exception as exc:
                if future and not future.done():
                    future.set_result('error')
                LOG.error('Capture session %s stopped after recording error: %s', ident, type(exc).__name__)
                self.forget_session(key, ident)
                try:
                    await self.stop_for_issue(ident, 'recording error')
                except Exception as issue_error:
                    LOG.error('Could not save capture interruption: %s', type(issue_error).__name__)
            finally:
                self.raw_queue.task_done()

    async def process_raw_event(self, key, ident, kind, data, received_at_ms):
        guild = self.bot.get_guild(key[0])
        channel = guild.get_channel_or_thread(key[1]) if guild else None
        record = await self.active_for(guild, channel)
        if not record or record[0] != ident:
            return
        if kind == 'MESSAGE_SNAPSHOT':
            payload = data['payload']
            message_id = int(payload['id'])
            prior = await db.fetchone('SELECT snapshot FROM capture_messages WHERE session_id=? AND message_id=?',
                                      ident, message_id)
            if (prior[0] if prior else None) != data['baseline']:
                return 'changed'
            if (str((payload.get('author') or {}).get('id')) != str(record[2]) or
                    str(payload.get('channel_id')) != str(key[1])):
                return 'error'
            captured = {name: value for name, value in payload.items() if name != 'referenced_message'}
            captured['author_id'] = str(record[2])
            reference = payload.get('message_reference') or {}
            captured['reference_message_id'] = reference.get('message_id') if isinstance(reference, dict) else None
            captured['_capture'] = {'source': 'rest_snapshot', 'received_at_ms': received_at_ms}
            if await self.append(ident, 'update' if prior else 'create', message_id, captured):
                await self.queue_media(ident, captured)
                return 'saved'
            self.forget_session(key, ident)
            return 'error'
        if kind == 'MESSAGE_CREATE':
            author = data.get('author') or {}
            if int(author.get('id', 0)) == record[1]:
                command = {'id': str(data['id']), 'author_id': str(record[1]), 'channel_id': str(key[1]),
                           'timestamp': data.get('timestamp'), 'content': data.get('content', ''),
                           '_capture': {'source': 'gateway', 'received_at_ms': received_at_ms}}
                if await self.append(ident, 'command', int(data['id']), command):
                    await self.queue_media(ident, command)
                else:
                    self.forget_session(key, ident)
                return
            if int(author.get('id', 0)) != record[2]:
                return
            # Referenced messages can belong to other channel participants; retain only their ID.
            captured = {name: value for name, value in data.items() if name != 'referenced_message'}
            captured['author_id'] = str(record[2])
            reference = data.get('message_reference') or {}
            captured['reference_message_id'] = reference.get('message_id') if isinstance(reference, dict) else None
            captured['_capture'] = {'source': 'gateway', 'received_at_ms': received_at_ms}
            if await self.append(ident, 'create', int(data['id']), captured):
                await self.queue_media(ident, captured)
            else:
                self.forget_session(key, ident)
        elif kind == 'MESSAGE_UPDATE':
            message_id = int(data['id'])
            prior = await db.fetchone('SELECT snapshot FROM capture_messages WHERE session_id=? AND message_id=?',
                                      ident, message_id)
            if not prior:
                return
            changed = {name: value for name, value in data.items()
                       if name not in ('id', 'guild_id', 'channel_id', 'referenced_message')}
            if not changed:
                return
            captured = json.loads(prior[0])
            captured.update(changed)
            captured['_capture'] = {'source': 'gateway', 'received_at_ms': received_at_ms,
                                    'updated_fields': sorted(changed)}
            if await self.append(ident, 'update', message_id, captured):
                await self.queue_media(ident, captured)
            else:
                self.forget_session(key, ident)
        elif kind in ('MESSAGE_REACTION_ADD', 'MESSAGE_REACTION_REMOVE'):
            message_id = int(data['message_id'])
            captured = {'id': str(message_id), 'user_id': data['user_id'], 'emoji': data.get('emoji'),
                        '_capture': {'source': 'gateway', 'received_at_ms': received_at_ms}}
            event = 'reaction_add' if kind == 'MESSAGE_REACTION_ADD' else 'reaction_remove'
            if await self.append(ident, event, message_id, captured):
                await self.queue_media(ident, captured)
        else:
            ids = data.get('ids', []) if kind == 'MESSAGE_DELETE_BULK' else [data['id']]
            for value in ids:
                message_id = int(value)
                prior = await db.fetchone('SELECT 1 FROM capture_messages WHERE session_id=? AND message_id=?', ident, message_id)
                if prior:
                    await self.append(ident, 'delete', message_id, {'id': str(message_id),
                                      '_capture': {'source': 'gateway', 'received_at_ms': received_at_ms}})

    @commands.Cog.listener()
    async def on_message(self, message):
        if self.raw_mode:
            return
        if not message.guild:
            return
        record = await self.active_for(message.guild, message.channel)
        if not record:
            return
        if message.author.id == record[1]:
            cached = self.active_channels.get((message.guild.id, message.channel.id))
            prefix = cached[3] if cached else ','
            if self.is_owner_command(message.content, prefix):
                command = {'id': str(message.id), 'author_id': str(message.author.id),
                           'channel_id': str(message.channel.id), 'timestamp': message.created_at.isoformat(),
                           'content': self.command_content(message.content, prefix), '_capture': {'source': 'normalized'}}
                if await self.append(record[0], 'command', message.id, command):
                    await self.queue_media(record[0], command)
            return
        if message.author.id != record[2] or not getattr(message.author, 'bot', False):
            return
        data = snapshot(message)
        data['_capture'] = {'source': 'normalized'}
        if await self.append(record[0], 'create', message.id, data):
            await self.queue_media(record[0], data)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if self.raw_mode:
            return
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
        if self.raw_mode:
            return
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
        if self.raw_mode:
            return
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
