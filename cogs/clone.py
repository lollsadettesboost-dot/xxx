"""Owner-controlled, additive copying of server structures."""
import asyncio
import hashlib
import io
import logging
import os
import random
import re
import time
import weakref
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils.components import AdminPanel, TextModal, header, panel, row, send_confirm
from utils import db
from utils.banners import banner
from utils.public_fetch import fetch_public, validate_url
from utils.ui import box, error, sep
from utils.webhook_snapshot import WebhookSnapshot

MEDIA_EXT = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif|png|jpg|jpeg|webp|heic)$', re.I)
VIDEO_EXT = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif)$', re.I)
URLS = re.compile(r'https?://[^\s<>"\')\]]+', re.I)


CLONE_TOGGLES = (('Roles', 'noroles', True), ('Categories', 'nocategories', True),
                 ('Channels', 'nochannels', True), ('Permissions', 'nopermissions', True),
                 ('Media', 'messages', False), ('Webhooks', 'webhooks', False))


def media_naming(prefix, mode, padding, start, extension):
    prefix = re.sub(r'[^A-Za-z0-9_-]', '_', prefix)[:60].strip('_')
    mode, extension = mode.lower(), extension.lower().lstrip('.')
    if not prefix or mode not in ('prefix', 'numbered', 'replace', 'suffix') or not 1 <= padding <= 4 or not 0 <= start <= 9_999_999 or extension not in ('keep', 'mp4', 'mov', 'webm'):
        raise ValueError('Choose a valid prefix, mode, padding, start number and extension.')
    return prefix, mode, padding, start, extension


def media_filename(naming, index, original_extension):
    prefix, mode, padding, start, extension = naming
    number = str(start + index).zfill(padding)
    stem = {'prefix': prefix + number, 'numbered': number, 'replace': prefix, 'suffix': number + '_' + prefix}[mode]
    return stem + (original_extension if extension == 'keep' else '.' + extension)


def media_urls(message):
    result = []
    def add(url, name=None, size=None):
        if not isinstance(url, str):
            return
        url = url.rstrip(')>.,')
        try:
            path = urlsplit(url).path
            name = name or path.rsplit('/', 1)[-1]
            if not MEDIA_EXT.search(name):
                return
            validate_url(url)
        except ValueError:
            return
        if not any(item[0] == url for item in result):
            result.append((url, name, size))
    for item in message.attachments:
        add(item.url, item.filename, item.size)
    for item in message.embeds:
        for media in (item.image, item.video):
            add(getattr(media, 'url', None))
    for url in URLS.findall(message.content or ''):
        add(url)
    return result


class ClonePanel(AdminPanel):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        self.options = set()

    async def allowed(self, interaction):
        if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                not await self.cog.bot.is_owner(interaction.user)):
            await interaction.response.send_message('This panel belongs to the bot owner.', ephemeral=True)
            return False
        return True

    async def view(self):
        select = ui.Select(placeholder='Choose what to copy...', options=[
            discord.SelectOption(label=label, value=value) for label, value in (
                ('Server structure', 'server'), ('Category', 'category'), ('Channel media', 'media'),
                ('Distribute videos', 'paid'), ('Webhooks', 'webhooks'), ('Stop clone', 'stop'),
                ('Hide channels', 'hide'), ('Restore visibility', 'unhide'))])

        async def choose(interaction):
            if not await self.allowed(interaction):
                return
            action = select.values[0]
            fields = {
                'server': [('Source server ID', '', False, True), ('Target server ID', '', False, True),
                           ('Options', ' '.join(sorted(self.options)), False, False, 'noroles nocategories webhooks')],
                'category': [('Source server ID', '', False, True), ('Target server ID', '', False, True),
                             ('Source category ID', '', False, True), ('Target category ID', '', False, False),
                             ('Options', 'webhooks' if 'webhooks' in self.options else '', False, False, 'webhooks')],
                'media': [('Source channel ID', '', False, True), ('Target channel ID', '', False, True),
                          ('Naming options', '', False, False, 'prefix mode padding start extension')],
                'paid': [('Source server ID', '', False, True), ('Target server ID', '', False, True),
                         ('First target channel ID', '', False, True), ('Second target channel ID', '', False, True),
                         ('Naming options', '', False, False, 'prefix mode padding start extension')],
                'stop': [('Target server or channel ID', '', False, True)],
                'webhooks': [('Source channel ID', '', False, True), ('Target channel ID', '', False, True)],
                'hide': [('Server ID', '', False, True), ('Count', '20', False, False)],
                'unhide': [('Server ID', '', False, True)],
            }[action]

            async def submit(i, values):
                counts = {'server': 2, 'category': 3, 'media': 2, 'paid': 4, 'stop': 1, 'hide': 1, 'unhide': 1, 'webhooks': 2}
                required = counts[action]
                if any(not re.fullmatch(r'[0-9]{1,20}', value.strip()) for value in values[:required]):
                    return await i.response.send_message('Enter numeric IDs.', ephemeral=True)
                ids = [int(value.strip()) for value in values[:required]]
                methods = {'server': self.cog.clone_server, 'category': self.cog.clone_category,
                           'media': self.cog.clone_media, 'paid': self.cog.clone_paid,
                           'stop': self.cog.stop_media, 'hide': self.cog.hide, 'unhide': self.cog.unhide,
                           'webhooks': self.cog.clone_webhooks}
                callback = methods[action].callback.__get__(self.cog)
                if action == 'server':
                    return await self.run(i, callback, *ids, options=values[2].strip())
                if action == 'category':
                    destination = values[3].strip() if len(values) > 3 else ''
                    if destination and not re.fullmatch(r'[0-9]{1,20}', destination):
                        return await i.response.send_message('Enter a numeric target category ID.', ephemeral=True)
                    return await self.run(i, callback, *ids, int(destination) if destination else None,
                                          options=values[4].strip() if len(values) > 4 else '')
                if action == 'hide':
                    count = values[1].strip() or '20'
                    if not count.isdigit():
                        return await i.response.send_message('Enter a whole number of channels.', ephemeral=True)
                    return await self.run(i, callback, *ids, int(count))
                if action in ('media', 'paid'):
                    settings = values[required].strip().split()
                    if len(settings) > 5:
                        return await i.response.send_message('Use prefix mode padding start extension.', ephemeral=True)
                    options = (settings + ['liability', 'prefix', '2', '1', 'keep'][len(settings):])
                    try:
                        options[2], options[3] = int(options[2]), int(options[3])
                    except ValueError:
                        return await i.response.send_message('Padding and start must be whole numbers.', ephemeral=True)
                    return await self.run(i, callback, *ids, *options)
                await self.run(i, callback, *ids)
            await interaction.response.send_modal(TextModal('Clone Setup', fields, submit))

        select.callback = choose
        toggles = [ui.ActionRow(), ui.ActionRow()]
        for index, (label, option, default) in enumerate(CLONE_TOGGLES):
            enabled = default != (option in self.options)
            control = ui.Button(label=label, style=discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary)
            async def toggle(interaction, key=option):
                if await self.allowed(interaction):
                    self.options.symmetric_difference_update({key})
                    await interaction.response.edit_message(view=await self.view())
            control.callback = toggle
            toggles[index // 5].add_item(control)
        return panel(banner('liability'), header(self.ctx.guild, '> Configure a copy.'), sep(),
                     ui.TextDisplay('### Clone\nChoose an action. Existing destination content is kept. '
                                    'Use the buttons to choose what Full Server Clone copies. '
                                    'Copying or changing visibility requires confirmation.'), sep(), row(select), *toggles)


@dataclass
class WebhookCopy:
    created: int = 0
    present: int = 0
    skipped: int = 0
    failed: int = 0
    messages: int = 0
    messages_present: int = 0
    messages_failed: int = 0
    messages_adjusted: int = 0
    messages_unmapped: int = 0
    reasons: dict[str, int] = field(default_factory=dict)

    def note(self, result, reason):
        setattr(self, result, getattr(self, result) + 1)
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def summary(self):
        reasons = '\n'.join(f'• {reason}: {count}' for reason, count in self.reasons.items())
        hooks = (f'**{self.created}** webhooks created · **{self.present}** already present · '
                 f'**{self.skipped}** skipped · **{self.failed}** failed.')
        messages = (f'**{self.messages}** messages copied · **{self.messages_present}** already copied · '
                    f'**{self.messages_adjusted}** adapted · **{self.messages_failed}** failed or unconfirmed.')
        if self.messages_unmapped:
            messages += f'\n**{self.messages_unmapped}** from excluded or unavailable webhooks skipped.'
        return '\n'.join(part for part in (hooks, messages, reasons) if part)


class Clone(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()
        self.media_stops = {}
        self.structure_stops = {}
        self.media_members = {}
        try:
            self.media_timeout = min(300, max(15, float(os.getenv("CLONE_MEDIA_TIMEOUT", "15"))))
        except ValueError:
            self.media_timeout = 15

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS clone_hidden_channels (guild_id INTEGER, channel_id INTEGER PRIMARY KEY, previous INTEGER)')
        await db.conn.executescript("""
            CREATE TABLE IF NOT EXISTS clone_media_checkpoint (
                source_message INTEGER NOT NULL, target_channel INTEGER NOT NULL, media_key TEXT NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source_message, target_channel, media_key)
            );
            CREATE TABLE IF NOT EXISTS clone_webhook_map (
                source_hook INTEGER NOT NULL, target_channel INTEGER NOT NULL, target_hook INTEGER,
                PRIMARY KEY (source_hook, target_channel)
            );
            CREATE TABLE IF NOT EXISTS clone_webhook_message (
                source_message INTEGER NOT NULL, target_channel INTEGER NOT NULL, target_message INTEGER,
                PRIMARY KEY (source_message, target_channel)
            );
        """)
        await db.conn.commit()

    def lock_for(self, guild_id):
        return self.locks.setdefault(guild_id, asyncio.Lock())

    @commands.group(name='clone', invoke_without_command=True, case_insensitive=True, hidden=True)
    @commands.is_owner()
    async def clone(self, ctx):
        """Copy server structures without deleting the destination's existing objects."""
        if ctx.guild:
            return await ctx.send(view=await ClonePanel(ctx, self).view())
        await ctx.send(view=box(ui.TextDisplay('### Clone\n`clone server <source server ID> <target server ID> [options]`\n'
                                              '`clone category <source server ID> <target server ID> <category ID> [target category ID] [webhooks]`\n'
                                              '`clone webhooks <source channel ID> <target channel ID> [profiles-only]`\n'
                                              '`clone media <source channel ID> <target channel ID> [prefix mode padding start extension]`\n'
                                              '`clone paid <source server ID> <target server ID> <target channel 1 ID> <target channel 2 ID> [prefix mode padding start extension]`\n'
                                              '`clone stop <target server or channel ID>`\n'
                                              '`clone hide <server ID> [count]` · `clone unhide <server ID>`\n'
                                              '-# Options: noroles, nocategories, nochannels, nopermissions, duplicates, messages, webhooks. '
                                              'Rename modes: prefix, numbered, replace, suffix. Extensions: keep, mp4, mov, webm. Confirmation is required.')))

    @clone.command(name='server')
    @commands.is_owner()
    async def clone_server(self, ctx, source_id: int, target_id: int, *, options: str = ''):
        selected = {item.lower() for item in options.split()}
        if selected - {'noroles', 'nocategories', 'nochannels', 'nopermissions', 'duplicates', 'messages', 'webhooks'}:
            return await ctx.send(view=error('Options: noroles, nocategories, nochannels, nopermissions, duplicates, messages, webhooks.'))
        await self.confirm_clone(ctx, source_id, target_id, None, selected)

    @clone.command(name='category')
    @commands.is_owner()
    async def clone_category(self, ctx, source_id: int, target_id: int, category_id: int,
                             target_category_id: Optional[int] = None, *, options: str = ''):
        selected = set(options.lower().split())
        if selected - {'webhooks'}:
            return await ctx.send(view=error('The available category option is webhooks.'))
        await self.confirm_clone(ctx, source_id, target_id, category_id, selected, target_category_id=target_category_id)

    async def webhook_access(self, source, target, user_id, *, history=False, files=False):
        channel_types = (discord.TextChannel, discord.ForumChannel)
        if (not isinstance(source, channel_types) or not isinstance(target, channel_types)
                or source.id == target.id):
            return False
        try:
            for channel in (source, target):
                actor = await channel.guild.fetch_member(user_id)
                for member in (actor, channel.guild.me):
                    if member is None:
                        return False
                    permissions = channel.permissions_for(member)
                    if not permissions.view_channel or not permissions.manage_webhooks:
                        return False
                    if history:
                        if channel is source and not permissions.read_message_history:
                            return False
                        if channel is target and not permissions.send_messages:
                            return False
                        if channel is target and files and member is channel.guild.me and not permissions.attach_files:
                            return False
        except (discord.HTTPException, asyncio.TimeoutError):
            return False
        return not history or (isinstance(source, discord.TextChannel) and isinstance(target, discord.TextChannel))

    async def copy_webhooks(self, source, target, *, user_id=None, stop=None, history=False):
        # discord.py's Webhook model does not expose application_id. Project
        # the authenticated response to metadata without reading its token.
        raw = await source._state.http.channel_webhooks(source.id)
        originals = [(int(h['id']), h['type'], h.get('application_id'), h.get('name'), h.get('avatar')) for h in raw]
        del raw
        existing = {h.id: h for h in await target.webhooks()}
        mapped = {}
        result = WebhookCopy()
        for ident, kind, application, name, avatar in originals:
            if stop is not None and stop.is_set():
                result.note('skipped', 'Operation stopped')
                continue
            if kind != discord.WebhookType.incoming.value or application is not None:
                result.note('skipped', 'Follower or application webhook')
                continue
            if not name:
                result.note('skipped', 'Webhook has no name')
                continue
            previous = await db.fetchone(
                'SELECT target_hook FROM clone_webhook_map WHERE source_hook=? AND target_channel=?', ident, target.id)
            if previous is not None:
                if previous[0] in existing:
                    result.present += 1
                    mapped[ident] = existing[previous[0]]
                    continue
                if previous[0] is None:
                    result.note('failed', 'Previous creation is unconfirmed; inspect the destination')
                    continue
                await db.execute(
                    'DELETE FROM clone_webhook_map WHERE source_hook=? AND target_channel=? AND target_hook=?',
                    ident, target.id, previous[0])
            if len(existing) >= 15:
                result.note('failed', 'Destination webhook limit reached')
                continue
            avatar_data = None
            if avatar:
                try:
                    avatar_data = await discord.Asset._from_avatar(source._state, ident, avatar).read()
                except (discord.DiscordException, asyncio.TimeoutError, OSError):
                    result.reasons['Avatar unavailable; copied without avatar'] = result.reasons.get(
                        'Avatar unavailable; copied without avatar', 0) + 1
            if stop is not None and stop.is_set():
                result.note('skipped', 'Operation stopped')
                continue
            if user_id is not None and not await self.webhook_access(source, target, user_id):
                result.note('failed', 'Source or destination permissions changed')
                continue
            async with db.transaction() as conn:
                async with conn.execute(
                    'INSERT OR IGNORE INTO clone_webhook_map (source_hook,target_channel) VALUES (?,?)',
                    (ident, target.id),
                ) as cursor:
                    reserved = cursor.rowcount == 1
            if not reserved:
                result.note('skipped', 'Another clone is handling this webhook')
                continue
            try:
                created = await target.create_webhook(name=name, avatar=avatar_data, reason='Webhook configuration clone')
            except (discord.HTTPException, asyncio.TimeoutError, OSError, ValueError) as exc:
                status = getattr(exc, 'status', 0)
                if isinstance(exc, ValueError) or 400 <= status < 500:
                    await db.execute('DELETE FROM clone_webhook_map WHERE source_hook=? AND target_channel=? AND target_hook IS NULL',
                                     ident, target.id)
                if status == 429:
                    result.note('failed', 'Discord rate limit')
                elif status == 400 or isinstance(exc, ValueError):
                    result.note('failed', 'Discord rejected the name, avatar, or channel limit')
                else:
                    result.note('failed', 'Discord could not confirm creation')
                continue
            await db.execute('UPDATE clone_webhook_map SET target_hook=? WHERE source_hook=? AND target_channel=?',
                             created.id, ident, target.id)
            existing[created.id] = mapped[ident] = created
            result.created += 1
        if history and mapped and (stop is None or not stop.is_set()):
            if getattr(source, 'history', None) is None or isinstance(target, discord.ForumChannel):
                result.note('messages_failed', 'Forum posts and threads are not included in webhook history')
            elif user_id is not None and not await self.webhook_access(source, target, user_id, history=True):
                result.note('messages_failed', 'History access or destination send permission missing')
            else:
                await self.replay_webhook_messages(source, target, mapped, result, user_id=user_id, stop=stop)
        return result

    async def replay_webhook_messages(self, source, target, mapped, result, *, user_id=None, stop=None):
        def stopped():
            return stop is not None and stop.is_set()

        try:
            limit = min(25 * 1024 * 1024, getattr(getattr(target, 'guild', None), 'filesize_limit', 25 * 1024 * 1024))
            async for message in source.history(limit=None, oldest_first=True):
                if stopped():
                    break
                if message.webhook_id not in mapped:
                    if message.webhook_id is not None:
                        result.messages_unmapped += 1
                    continue
                hook = mapped[message.webhook_id]
                args = (message.id, target.id)
                previous = await db.fetchone(
                    'SELECT target_message FROM clone_webhook_message WHERE source_message=? AND target_channel=?', *args)
                if previous is not None:
                    if previous[0] is None:
                        result.note('messages_failed', 'Earlier delivery unconfirmed; inspect destination')
                    else:
                        result.messages_present += 1
                    continue
                if user_id is not None and not await self.webhook_access(source, target, user_id, history=True):
                    result.note('messages_failed', 'History permissions changed; stopped copying messages')
                    break
                if stopped():
                    break
                snapshot = None
                try:
                    snapshot = await WebhookSnapshot.build(message, limit=limit, timeout=self.media_timeout,
                                                           download=fetch_public)
                    if stopped():
                        break
                    if user_id is not None and not await self.webhook_access(
                        source, target, user_id, history=True, files=bool(snapshot.files)
                    ):
                        result.note('messages_failed', 'Permissions changed or destination cannot attach files')
                        continue
                    async with db.transaction() as conn:
                        async with conn.execute(
                            'INSERT OR IGNORE INTO clone_webhook_message (source_message,target_channel) VALUES (?,?)', args
                        ) as cursor:
                            if cursor.rowcount != 1:
                                continue
                    try:
                        sent = await hook.send(**snapshot.options)
                    except (discord.HTTPException, ValueError) as exc:
                        if isinstance(exc, ValueError) or 400 <= exc.status < 500:
                            await db.execute('DELETE FROM clone_webhook_message '
                                             'WHERE source_message=? AND target_channel=? AND target_message IS NULL', *args)
                        raise
                    await db.execute('UPDATE clone_webhook_message SET target_message=? '
                                     'WHERE source_message=? AND target_channel=?', sent.id, *args)
                    result.messages += 1
                    result.messages_adjusted += int(snapshot.adjusted)
                except (TypeError, ValueError, aiohttp.ClientError, OSError, asyncio.TimeoutError, discord.HTTPException):
                    result.note('messages_failed', 'Discord rejected a message, or its delivery could not be confirmed')
                finally:
                    if snapshot:
                        snapshot.close()
        except (discord.HTTPException, asyncio.TimeoutError, OSError):
            result.note('messages_failed', 'Could not read the remaining source history')

    @clone.command(name='webhooks', aliases=['webhook'])
    @commands.is_owner()
    async def clone_webhooks(self, ctx, source_id: int, target_id: int, *, options: str = ''):
        """Copy incoming webhooks and replay their messages in a different channel."""
        option = options.strip().lower()
        if option not in ('', 'profiles-only'):
            return await ctx.send(view=error('Use no option to include messages, or use profiles-only.'))
        source, target = self.bot.get_channel(source_id), self.bot.get_channel(target_id)
        access_error = 'You and I need Manage Webhooks and channel access in both channels.'
        if not await self.webhook_access(source, target, ctx.author.id):
            return await ctx.send(view=error(access_error))
        history = not option and isinstance(source, discord.TextChannel) and isinstance(target, discord.TextChannel)
        if history and not await self.webhook_access(source, target, ctx.author.id, history=True):
            return await ctx.send(view=error('We also need Read Message History in the source and Send Messages in the destination.'))
        lock = self.lock_for(target.guild.id)
        started = False

        async def confirm(interaction):
            nonlocal started
            if started or not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            if started or lock.locked() or target.id in self.media_stops:
                return await interaction.response.send_message('A clone is already running in that destination.', ephemeral=True)
            started = True
            stop = asyncio.Event()
            progress = None
            try:
                async with lock:
                    self.media_stops[target.id] = stop
                    progress = await self.progress_message(interaction)
                    if progress is None:
                        started = False
                        return
                    if not await self.webhook_access(source, target, interaction.user.id, history=history):
                        started = False
                        return await self.update_progress(progress, 'Access changed. Nothing was copied.')
                    result = await self.copy_webhooks(source, target, user_id=interaction.user.id, stop=stop, history=history)
                    title = 'Webhook clone stopped' if stop.is_set() else 'Webhook clone finished'
                    await self.update_progress(progress, f'### {title}\n{result.summary()}')
            except (discord.HTTPException, asyncio.TimeoutError):
                if progress:
                    await self.update_progress(progress, 'Discord could not complete the clone. You can retry it.')
            finally:
                if self.media_stops.get(target.id) is stop:
                    self.media_stops.pop(target.id, None)

        note = (' This also replays public messages from those webhooks into the destination, including supported embeds '
                'and layouts, with mentions turned off. Verify who can view the destination first.' if history else
                ' This copies profiles only. Webhook history is supported for text and announcement channels.')
        await send_confirm(ctx, f'Copy incoming webhooks from channel `{source.id}` to channel `{target.id}`? '
                           'Existing copies will be reused.' + note, 'Copy Webhooks', confirm, 'Webhook clone cancelled.')

    @staticmethod
    async def progress_message(interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await interaction.user.send('Clone started. This message will show the result.',
                                                  allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await interaction.followup.send('Enable DMs and try again. Nothing was copied.', ephemeral=True)
            return None
        try:
            await interaction.followup.send('Clone progress is in your DMs.', ephemeral=True)
        except discord.HTTPException:
            logging.warning('Could not acknowledge the clone progress DM')
        return message

    @staticmethod
    async def update_progress(message, text):
        try:
            await message.edit(content=text[:1950], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logging.warning('Could not update the clone progress DM')

    async def media_access(self, source, target, user_id, *, cached=False):
        if not source or not target or source.id == target.id or not getattr(source, 'guild', None) or not getattr(target, 'guild', None):
            return False
        if not hasattr(source, 'history') or not hasattr(target, 'send') or not source.guild.me or not target.guild.me:
            return False
        try:
            async def member(guild):
                key = (guild.id, user_id)
                now = time.monotonic()
                prior = self.media_members.get(key)
                if cached and prior and now - prior[0] < 5:
                    return prior[1]
                fetched = await guild.fetch_member(user_id)
                if len(self.media_members) >= 256:
                    self.media_members.clear()
                self.media_members[key] = (now, fetched)
                return fetched

            actor_source = await member(source.guild)
            actor_target = actor_source if source.guild.id == target.guild.id else await member(target.guild)
        except (discord.HTTPException, asyncio.TimeoutError):
            return False
        sp, bp = source.permissions_for(actor_source), source.permissions_for(source.guild.me)
        tp, bt = target.permissions_for(actor_target), target.permissions_for(target.guild.me)
        return (sp.view_channel and sp.read_message_history and bp.view_channel and bp.read_message_history and
                tp.view_channel and tp.send_messages and bt.view_channel and bt.send_messages and bt.attach_files)

    @clone.command(name='media')
    @commands.is_owner()
    async def clone_media(self, ctx, source_id: int, target_id: int, prefix: str = 'liability', mode: str = 'prefix',
                          padding: int = 2, start: int = 1, extension: str = 'keep'):
        """Copy media from a source channel to a different target channel."""
        source, target = self.bot.get_channel(source_id), self.bot.get_channel(target_id)
        if not await self.media_access(source, target, ctx.author.id):
            return await ctx.send(view=error('You and I need access to the source history and target channel.'))
        try:
            naming = media_naming(prefix, mode, padding, start, extension)
        except ValueError as exc:
            return await ctx.send(view=error(str(exc)))
        if target_id in self.media_stops:
            return await ctx.send(view=error('Media copying is already running for that channel.'))
        started = False
        async def confirm(interaction):
            nonlocal started
            if started or not await self.bot.is_owner(interaction.user) or target_id in self.media_stops:
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            if not await self.media_access(source, target, interaction.user.id):
                return await interaction.response.send_message('Access to the source or target changed.', ephemeral=True)
            started = True
            stop = asyncio.Event()
            self.media_stops[target_id] = stop
            progress = None
            try:
                progress = await self.progress_message(interaction)
                if progress is None:
                    started = False
                    return
                copied, linked, failed, stopped = await self.copy_media(source, target, interaction.user.id, naming[0], stop, naming=naming)
                text = (f'### Media Copy {"Stopped" if stopped else "Finished"}\n**{copied}** uploaded · '
                        f'**{linked}** temporary links (not archived) · **{failed}** failed or awaiting verification.')
                await self.update_progress(progress, text)
            except Exception:
                logging.exception('Media clone stopped')
                if progress:
                    await self.update_progress(progress, 'Media copy stopped. Some files may already have been sent.')
            finally:
                self.media_stops.pop(target_id, None)
        warning = ' Changing the extension renames files without converting them.' if naming[4] != 'keep' else ''
        await send_confirm(ctx, f'Copy the media history from <#{source_id}> to <#{target_id}>? Existing messages are kept.' + warning, 'Copy Media', confirm, 'Media copy cancelled.')

    @clone.command(name='paid')
    @commands.is_owner()
    async def clone_paid(self, ctx, source_id: int, target_id: int, first_id: int, second_id: int,
                         prefix: str = 'liability', mode: str = 'prefix', padding: int = 2, start: int = 1, extension: str = 'keep'):
        """Clone a structure and distribute source videos between two selected channels."""
        source, target = self.bot.get_guild(source_id), self.bot.get_guild(target_id)
        first, second = self.bot.get_channel(first_id), self.bot.get_channel(second_id)
        if (not source or not target or source_id == target_id or first_id == second_id or
                not first or not second or not getattr(first, 'guild', None) or not getattr(second, 'guild', None) or
                first.guild.id != target_id or second.guild.id != target_id or
                not target.me or not target.me.guild_permissions.manage_channels or not target.me.guild_permissions.manage_roles):
            return await ctx.send(view=error('Choose different source and target servers and two target channels. I need Manage Roles and Manage Channels in the target.'))
        if first_id in self.media_stops or second_id in self.media_stops:
            return await ctx.send(view=error('A media copy is already running for one of those channels.'))
        try:
            naming = media_naming(prefix, mode, padding, start, extension)
        except ValueError as exc:
            return await ctx.send(view=error(str(exc)))
        actor = await self.hide_actor(target, ctx.author.id)
        if not actor:
            return await ctx.send(view=error('You need Manage Channels in the target server.'))
        if any(not channel.permissions_for(actor).view_channel or not channel.permissions_for(actor).send_messages or
               not channel.permissions_for(target.me).view_channel or not channel.permissions_for(target.me).send_messages or
               not channel.permissions_for(target.me).attach_files for channel in (first, second)):
            return await ctx.send(view=error('You and I need permission to use both target channels.'))
        started = False
        async def confirm(interaction):
            nonlocal started
            if started or not await self.bot.is_owner(interaction.user) or first_id in self.media_stops or second_id in self.media_stops:
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            started = True
            stop = asyncio.Event()
            self.media_stops[first_id] = self.media_stops[second_id] = stop
            progress = None
            try:
                progress = await self.progress_message(interaction)
                if progress is None:
                    started = False
                    return
                async with self.lock_for(target_id):
                    if not await self.structure_access(source, target, interaction.user.id):
                        await self.update_progress(progress, 'Source or destination permissions changed. Nothing was copied.')
                        return
                    self.structure_stops[target_id] = stop
                    counts, problems, _ = await self.copy_structure(source, target, stop=stop)
                    sent, linked, failed, stopped = await self.distribute_videos(source, (first, second), interaction.user.id, stop, naming=naming)
                text = (f'### Paid Setup {"Stopped" if stopped else "Finished"}\n'
                        f'**{counts[0]}** roles · **{counts[1]}** categories · **{counts[2]}** channels created.\n'
                        f'**{sent}** videos uploaded · **{linked}** temporary links (not archived) · **{failed}** transfers failed or awaiting verification.\n'
                        f'**{len(problems)}** structure notices.')
                await self.update_progress(progress, text)
            except Exception:
                logging.exception('Paid clone stopped')
                if progress:
                    await self.update_progress(progress, 'Setup stopped. Some objects or media may already have been copied.')
            finally:
                if self.structure_stops.get(target_id) is stop:
                    self.structure_stops.pop(target_id, None)
                self.media_stops.pop(first_id, None)
                self.media_stops.pop(second_id, None)
        warning = ' Changing the extension renames files without converting them.' if naming[4] != 'keep' else ''
        await send_confirm(ctx, f'Copy server structure and distribute source videos between <#{first_id}> and <#{second_id}>? Their existing visibility and permissions determine who can see the videos.' + warning, 'Start Setup', confirm, 'Clone setup cancelled.')

    async def distribute_videos(self, source, destinations, user_id, stop, *, naming=('liability', 'prefix', 2, 1, 'keep')):
        channels = [channel for channel in await source.fetch_channels()
                    if channel.type in (discord.ChannelType.text, discord.ChannelType.news)]
        random.shuffle(channels)
        sent = linked = failed = ordinal = 0
        for channel in channels:
            if stop.is_set():
                return sent, linked, failed, True
            if not all(await asyncio.gather(*(self.media_access(channel, target, user_id) for target in destinations))):
                failed += 1
                continue
            try:
                async for message in channel.history(limit=None, oldest_first=True):
                    for url, name, size in media_urls(message):
                        if not VIDEO_EXT.search(name):
                            continue
                        target = destinations[(ordinal // 2) % 2]
                        ordinal += 1
                        checkpoint = self.checkpoint(message, target, url)
                        states = await asyncio.gather(*(self.media_state(self.checkpoint(message, dest, url)) for dest in destinations))
                        if any(state is not None for state in states):
                            failed += int(0 in states and 1 not in states)
                            continue
                        if stop.is_set() or not await self.media_access(channel, target, user_id):
                            return sent, linked, failed, True
                        limit = min(25 * 1024 * 1024, target.guild.filesize_limit)
                        if size is not None and size > limit:
                            try:
                                if await self.post_media(target, checkpoint, content=url):
                                    linked += 1
                            except (discord.HTTPException, OSError, asyncio.TimeoutError):
                                failed += 1
                            continue
                        try:
                            data = await fetch_public(url, limit=limit, timeout_seconds=self.media_timeout)
                            if stop.is_set() or not await self.media_access(channel, target, user_id):
                                return sent, linked, failed, True
                            extension = VIDEO_EXT.search(name).group(0).lower()
                            upload = discord.File(io.BytesIO(data), filename=media_filename(naming, ordinal - 1, extension))
                            try:
                                if await self.post_media(target, checkpoint, file=upload):
                                    sent += 1
                            finally:
                                upload.close()
                        except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.HTTPException):
                            failed += 1
            except (discord.HTTPException, asyncio.TimeoutError):
                failed += 1
        return sent, linked, failed, False

    @clone.command(name='stop')
    @commands.is_owner()
    async def stop_media(self, ctx, target_id: int):
        event = self.structure_stops.get(target_id) or self.media_stops.get(target_id)
        if not event:
            return await ctx.send(view=error('No clone is running for that server or channel.'))
        event.set()
        await ctx.send(view=box(ui.TextDisplay('Stopping the clone after the current operation.')))

    async def hide_actor(self, guild, user_id):
        if not guild or not guild.me or not guild.me.guild_permissions.manage_channels:
            return None
        try:
            member = await guild.fetch_member(user_id)
        except (discord.HTTPException, asyncio.TimeoutError):
            return None
        return member if member.guild_permissions.manage_channels else None

    @clone.command(name='hide')
    @commands.is_owner()
    async def hide(self, ctx, guild_id: int, count: int = 20):
        """Hide randomly selected text channels from @everyone after confirmation."""
        guild = self.bot.get_guild(guild_id)
        actor = await self.hide_actor(guild, ctx.author.id)
        if not actor or not 1 <= count <= 200:
            return await ctx.send(view=error('Choose 1–200 channels in a server where you and I can manage channels.'))
        rows = await db.fetchall('SELECT channel_id FROM clone_hidden_channels WHERE guild_id=?', guild_id)
        saved = {row[0] for row in rows}
        candidates = [c for c in guild.text_channels if c.id not in saved and c.overwrites_for(guild.default_role).view_channel is not False
                      and c.permissions_for(actor).manage_channels and c.permissions_for(guild.me).manage_channels]
        selected = random.sample(candidates, min(count, len(candidates)))
        if not selected:
            return await ctx.send(view=error('No eligible channels were found.'))
        names = ', '.join(f'`{discord.utils.escape_markdown(c.name[:60])}`' for c in selected[:10])
        started = False
        async def confirm(interaction):
            nonlocal started
            actor_now = await self.hide_actor(guild, interaction.user.id)
            if started or not await self.bot.is_owner(interaction.user) or not actor_now:
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            started = True
            await interaction.response.defer()
            changed = failed = 0
            async with self.lock_for(guild.id):
                for index, old in enumerate(selected):
                    actor_now = await self.hide_actor(guild, interaction.user.id)
                    if not actor_now:
                        failed += len(selected) - index
                        break
                    try:
                        channel = await guild.fetch_channel(old.id)
                    except (discord.HTTPException, asyncio.TimeoutError):
                        failed += 1
                        continue
                    if not channel.permissions_for(actor_now).manage_channels or not channel.permissions_for(guild.me).manage_channels:
                        failed += 1
                        continue
                    overwrite = channel.overwrites_for(guild.default_role)
                    if overwrite.view_channel is False or await db.fetchone('SELECT 1 FROM clone_hidden_channels WHERE channel_id=?', channel.id):
                        failed += 1
                        continue
                    previous = None if overwrite.view_channel is None else int(overwrite.view_channel)
                    await db.execute('INSERT INTO clone_hidden_channels VALUES (?,?,?)', guild.id, channel.id, previous)
                    overwrite.view_channel = False
                    try:
                        await channel.set_permissions(guild.default_role, overwrite=overwrite, reason='Clone hide channels')
                        changed += 1
                    except (discord.HTTPException, asyncio.TimeoutError):
                        failed += 1
            await interaction.message.edit(embed=None, view=box(ui.TextDisplay(f'Hidden **{changed}** channels · **{failed}** skipped or uncertain. Use `clone unhide {guild.id}` to restore their previous visibility.')))
        await send_confirm(ctx, f'Hide **{len(selected)}** selected channels from @everyone? {names}' + (f' and {len(selected)-10} more.' if len(selected) > 10 else '.'), 'Hide Channels', confirm, 'Channel hiding cancelled.')

    @clone.command(name='unhide')
    @commands.is_owner()
    async def unhide(self, ctx, guild_id: int):
        """Restore visibility saved by clone hide."""
        guild = self.bot.get_guild(guild_id)
        actor = await self.hide_actor(guild, ctx.author.id)
        if not actor:
            return await ctx.send(view=error('You and I need Manage Channels in that server.'))
        rows = await db.fetchall('SELECT channel_id,previous FROM clone_hidden_channels WHERE guild_id=?', guild_id)
        if not rows:
            return await ctx.send(view=error('No saved hidden channels were found.'))
        started = False
        async def confirm(interaction):
            nonlocal started
            actor_now = await self.hide_actor(guild, interaction.user.id)
            if started or not await self.bot.is_owner(interaction.user) or not actor_now:
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            started = True
            await interaction.response.defer()
            changed = failed = 0
            async with self.lock_for(guild.id):
                for index, (channel_id, _) in enumerate(rows):
                    actor_now = await self.hide_actor(guild, interaction.user.id)
                    if not actor_now:
                        failed += len(rows) - index
                        break
                    current = await db.fetchone('SELECT previous FROM clone_hidden_channels WHERE guild_id=? AND channel_id=?', guild_id, channel_id)
                    if current is None:
                        continue
                    previous = current[0]
                    try:
                        channel = await guild.fetch_channel(channel_id)
                    except discord.NotFound:
                        await db.execute('DELETE FROM clone_hidden_channels WHERE channel_id=?', channel_id)
                        continue
                    except (discord.HTTPException, asyncio.TimeoutError):
                        failed += 1
                        continue
                    if not channel.permissions_for(actor_now).manage_channels or not channel.permissions_for(guild.me).manage_channels:
                        failed += 1
                        continue
                    overwrite = channel.overwrites_for(guild.default_role)
                    old_value = None if previous is None else bool(previous)
                    if overwrite.view_channel is old_value:
                        await db.execute('DELETE FROM clone_hidden_channels WHERE channel_id=?', channel_id)
                        continue
                    if overwrite.view_channel is not False:
                        failed += 1
                        continue
                    overwrite.view_channel = old_value
                    try:
                        await channel.set_permissions(guild.default_role, overwrite=overwrite, reason='Restore visibility after clone hide')
                        await db.execute('DELETE FROM clone_hidden_channels WHERE channel_id=?', channel_id)
                        changed += 1
                    except (discord.HTTPException, asyncio.TimeoutError):
                        failed += 1
            await interaction.message.edit(embed=None, view=box(ui.TextDisplay(f'Restored **{changed}** channels · **{failed}** skipped.')))
        await send_confirm(ctx, f'Restore the previous @everyone visibility of up to **{len(rows)}** channels?', 'Restore Visibility', confirm, 'Visibility restore cancelled.')

    @staticmethod
    def checkpoint(message, target, url):
        if getattr(message, 'id', None) is None or getattr(target, 'id', None) is None:
            return None
        parsed = urlsplit(url)
        if parsed.hostname in {'cdn.discordapp.com', 'media.discordapp.net'}:
            url = parsed._replace(query='', fragment='').geturl()
        return message.id, target.id, hashlib.sha256(url.encode()).hexdigest()

    @staticmethod
    async def media_state(checkpoint):
        if checkpoint is not None:
            row = await db.fetchone(
                'SELECT completed FROM clone_media_checkpoint WHERE source_message=? AND target_channel=? AND media_key=?',
                *checkpoint)
            if row is not None:
                return row[0]
        return None

    @staticmethod
    async def post_media(target, checkpoint, **kwargs):
        if checkpoint is not None:
            async with db.transaction() as conn:
                async with conn.execute(
                    'INSERT OR IGNORE INTO clone_media_checkpoint (source_message,target_channel,media_key) VALUES (?,?,?)',
                    checkpoint,
                ) as cursor:
                    if cursor.rowcount != 1:
                        return False
        try:
            await target.send(allowed_mentions=discord.AllowedMentions.none(), **kwargs)
        except discord.HTTPException as exc:
            if checkpoint is not None and 400 <= exc.status < 500:
                await db.execute('DELETE FROM clone_media_checkpoint WHERE source_message=? AND target_channel=? '
                                 'AND media_key=? AND completed=0', *checkpoint)
            raise
        if checkpoint is not None:
            await db.execute('UPDATE clone_media_checkpoint SET completed=1 WHERE source_message=? AND target_channel=? '
                             'AND media_key=?', *checkpoint)
        return True

    async def copy_media(self, source, target, user_id, prefix, stop, *, video_only=False, naming=None,
                         skip_replayed_webhooks=False):
        copied = linked = failed = ordinal = 0
        naming = naming or media_naming(prefix, 'prefix', 2, 1, 'keep')
        limit = min(25 * 1024 * 1024, target.guild.filesize_limit)
        async for message in source.history(limit=None, oldest_first=True):
            if stop.is_set() or not await self.media_access(source, target, user_id, cached=True):
                return copied, linked, failed, True
            if skip_replayed_webhooks and getattr(message, 'webhook_id', None) and await db.fetchone(
                'SELECT 1 FROM clone_webhook_message WHERE source_message=? AND target_channel=? AND target_message IS NOT NULL',
                message.id, target.id,
            ):
                continue
            for url, name, size in media_urls(message):
                if video_only and not VIDEO_EXT.search(name):
                    continue
                if stop.is_set() or not await self.media_access(source, target, user_id, cached=True):
                    return copied, linked, failed, True
                ordinal += 1
                checkpoint = self.checkpoint(message, target, url)
                state = await self.media_state(checkpoint)
                if state is not None:
                    failed += int(state == 0)
                    continue
                extension = MEDIA_EXT.search(name).group(0).lower()
                if size is not None and size > limit:
                    if stop.is_set() or not await self.media_access(source, target, user_id):
                        return copied, linked, failed, True
                    try:
                        if await self.post_media(target, checkpoint, content=url):
                            linked += 1
                    except (discord.HTTPException, OSError, asyncio.TimeoutError):
                        failed += 1
                    continue
                try:
                    data = await fetch_public(url, limit=limit, timeout_seconds=self.media_timeout)
                    if stop.is_set() or not await self.media_access(source, target, user_id):
                        return copied, linked, failed, True
                    upload = discord.File(io.BytesIO(data), filename=media_filename(naming, ordinal - 1, extension))
                    try:
                        if await self.post_media(target, checkpoint, file=upload):
                            copied += 1
                    finally:
                        upload.close()
                except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.HTTPException):
                    failed += 1
        return copied, linked, failed, False

    async def structure_access(self, source, target, user_id):
        if source is None or target is None or source.id == target.id:
            return False
        try:
            for guild in (source, target):
                actor = await guild.fetch_member(user_id)
                if not guild.me or not all(member.guild_permissions.manage_channels for member in (actor, guild.me)):
                    return False
                if guild.id == target.id and not all(member.guild_permissions.manage_roles for member in (actor, guild.me)):
                    return False
        except (discord.HTTPException, asyncio.TimeoutError):
            return False
        return True

    async def confirm_clone(self, ctx, source_id, target_id, category_id, options=frozenset(), *, target_category_id=None):
        source, target = self.bot.get_guild(source_id), self.bot.get_guild(target_id)
        access_error = 'You and I need Manage Channels in both servers and Manage Roles in the destination.'
        if not await self.structure_access(source, target, ctx.author.id):
            return await ctx.send(view=error(access_error))
        lock = self.lock_for(target_id)
        if lock.locked():
            return await ctx.send(view=error('A clone is already running in that target server.'))
        started = False

        async def confirm(interaction):
            nonlocal started
            if started or lock.locked() or not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            if started or lock.locked():
                return await interaction.response.send_message('A clone is already running.', ephemeral=True)
            started = True
            stop = asyncio.Event()
            progress = None
            try:
                async with lock:
                    self.structure_stops[target_id] = stop
                    progress = await self.progress_message(interaction)
                    if progress is None:
                        started = False
                        return
                    if not await self.structure_access(source, target, interaction.user.id):
                        started = False
                        return await self.update_progress(progress, access_error)
                    counts, problems, channels = await self.copy_structure(
                        source, target, category_id, options=options, target_category_id=target_category_id, stop=stop)
                    media_count = media_linked = media_failed = 0
                    media = category_id is not None or 'messages' in options
                    hook_results = WebhookCopy()
                    for source_channel, target_channel in channels:
                        if stop.is_set():
                            break
                        text_channel = source_channel.type in (discord.ChannelType.text, discord.ChannelType.news)
                        if 'webhooks' in options and (text_channel or source_channel.type is discord.ChannelType.forum):
                            if not await self.webhook_access(source_channel, target_channel, interaction.user.id):
                                hook_results.note('skipped', 'Manage Webhooks or channel access missing')
                            else:
                                try:
                                    result = await self.copy_webhooks(source_channel, target_channel,
                                                                     user_id=interaction.user.id, stop=stop, history=text_channel)
                                except (discord.HTTPException, asyncio.TimeoutError):
                                    hook_results.note('failed', 'Could not list channel webhooks')
                                else:
                                    for key in ('created', 'present', 'skipped', 'failed', 'messages', 'messages_present',
                                                'messages_failed', 'messages_adjusted', 'messages_unmapped'):
                                        setattr(hook_results, key, getattr(hook_results, key) + getattr(result, key))
                                    for reason, n in result.reasons.items():
                                        hook_results.reasons[reason] = hook_results.reasons.get(reason, 0) + n
                        if not media or not text_channel or stop.is_set():
                            continue
                        if target_channel.id in self.media_stops or not await self.media_access(
                            source_channel, target_channel, interaction.user.id
                        ):
                            media_failed += 1
                            continue
                        self.media_stops[target_channel.id] = stop
                        try:
                            uploaded, linked, failed, stopped = await self.copy_media(
                                source_channel, target_channel, interaction.user.id, 'liability', stop,
                                video_only=category_id is not None, skip_replayed_webhooks='webhooks' in options)
                            media_count += uploaded
                            media_linked += linked
                            media_failed += failed + int(stopped and not stop.is_set())
                        except (discord.HTTPException, asyncio.TimeoutError):
                            media_failed += 1
                            problems.append(f'Could not read media history in channel `{source_channel.id}`.')
                        finally:
                            self.media_stops.pop(target_channel.id, None)
                    title = 'Clone Stopped' if stop.is_set() else 'Clone Finished'
                    text = (f'### {title}\n**{counts[0]}** roles · **{counts[1]}** categories · '
                            f'**{counts[2]}** channels created.\n**{len(problems)}** structure or channel notices.')
                    if media:
                        text += (f'\n**{media_count}** files uploaded · **{media_linked}** temporary links (not archived) '
                                 f'· **{media_failed}** transfers failed or awaiting verification.')
                    if 'webhooks' in options:
                        text += '\n### Webhooks\n' + hook_results.summary()
                    if problems:
                        text += '\n' + '\n'.join(problems[:10])
                    await self.update_progress(progress, text)
            except ValueError as exc:
                if progress:
                    await self.update_progress(progress, str(exc))
            except Exception:
                logging.exception('Server clone stopped')
                if progress:
                    await self.update_progress(progress, 'Clone stopped. Some objects may already have been created.')
            finally:
                if self.structure_stops.get(target_id) is stop:
                    self.structure_stops.pop(target_id, None)

        name1, name2 = (discord.utils.escape_markdown(g.name)[:100] for g in (source, target))
        media_note = (' Media will be visible to people with access to the matching target channels.'
                      if category_id is not None or 'messages' in options else ' No messages are copied by this operation.')
        if 'nopermissions' in options:
            media_note += ' Permissions will not be copied, which can make channels visible to more people.'
        if options:
            media_note += ' Options: ' + ', '.join(sorted(options)) + '.'
        if 'webhooks' in options:
            media_note += ' Incoming webhooks and their text-channel messages will be copied where permissions allow. Check destination visibility.'
        if target_category_id is not None:
            media_note += f' Channels will go into target category `{target_category_id}`.'
        await send_confirm(ctx, f'Copy structure from **{name1}** to **{name2}**? Existing matching roles and channels will be reused.'
                           + media_note, 'Start Clone', confirm, 'Clone cancelled.')

    async def copy_structure(self, source, target, category_id=None, *, options=frozenset(), target_category_id=None, stop=None):
        """Copy roles and channels, failing closed on unmapped overwrites."""
        source_roles, target_roles = await asyncio.gather(source.fetch_roles(), target.fetch_roles())
        source_channels, target_channels = await asyncio.gather(source.fetch_channels(), target.fetch_channels())
        source_categories = [c for c in source_channels if c.type == discord.ChannelType.category]
        if category_id is not None and not any(c.id == category_id for c in source_categories):
            raise ValueError('Source category not found.')
        destination = next((c for c in target_channels if c.id == target_category_id and
                            c.type == discord.ChannelType.category), None)
        if target_category_id is not None and (category_id is None or destination is None):
            raise ValueError('Target category not found in the destination server.')
        if category_id is not None:
            source_channels = [c for c in source_channels if c.id == category_id or c.category_id == category_id]
        issues = []
        counts = [0, 0, 0]
        mapped_channels = []
        mapped_roles = {source.id: target.default_role}
        def stopped():
            return stop is not None and stop.is_set()

        used_roles = {principal.id for channel in source_channels for principal in channel.overwrites
                      if isinstance(principal, discord.Role) or getattr(principal, 'type', None) is discord.Role}
        source_role_ids = {role.id for role in source_roles}
        managed_ids = {role.id for role in source_roles if role.managed}

        def bot_role_id(role):
            return getattr(getattr(role, 'tags', None), 'bot_id', None)

        created_roles = []
        for role in sorted(source_roles, key=lambda r: (r.position, -r.id)):
            if stopped():
                return counts, issues, mapped_channels
            if (role.id == source.id or
                    (category_id is not None and (role.id not in used_roles or 'nopermissions' in options))):
                continue
            if role.managed:
                bot_id = bot_role_id(role)
                matches = [r for r in target_roles if r.managed and bot_id is not None and bot_role_id(r) == bot_id]
                if len(matches) == 1:
                    mapped_roles[role.id] = matches[0]
                continue
            matches = [r for r in target_roles if not r.managed and r.name == role.name]
            if len(matches) == 1 and matches[0].permissions.value == role.permissions.value:
                mapped_roles[role.id] = matches[0]
            elif matches:
                issues.append(f'Role `{role.name[:80]}` has an ambiguous or incompatible match.')
            elif 'noroles' in options:
                continue
            else:
                try:
                    new = await target.create_role(name=role.name, permissions=role.permissions, colour=role.colour,
                                                   hoist=role.hoist, mentionable=role.mentionable, reason='Server structure clone')
                    mapped_roles[role.id] = new
                    target_roles.append(new)
                    created_roles.append(new)
                    counts[0] += 1
                except (discord.HTTPException, asyncio.TimeoutError):
                    issues.append(f'Could not create role `{role.name[:80]}`.')

        me = getattr(target, 'me', None)
        if len(created_roles) > 1 and me and not stopped():
            if len(created_roles) >= me.top_role.position:
                issues.append('Created roles could not be ordered below my highest role.')
            else:
                try:
                    await target.edit_role_positions(positions={role: n for n, role in enumerate(created_roles, 1)},
                                                     reason='Server structure clone')
                except (discord.HTTPException, asyncio.TimeoutError):
                    issues.append('Discord refused to reorder the new roles.')

        members = {}

        async def overwrites(channel):
            if 'nopermissions' in options:
                return {}
            result = {}
            for original, value in channel.overwrites.items():
                is_role = (isinstance(original, discord.Role) or getattr(original, 'type', None) is discord.Role
                           or (isinstance(original, discord.Object) and original.id in source_role_ids))
                if is_role:
                    destination = mapped_roles.get(original.id)
                else:
                    if original.id not in members:
                        member = target.get_member(original.id)
                        if member is None:
                            try:
                                member = await target.fetch_member(original.id)
                            except discord.NotFound:
                                pass
                        members[original.id] = member
                    destination = members[original.id]
                if destination is None:
                    if (not is_role or original.id in managed_ids) and not value.pair()[1].value:
                        issues.append(f'`{channel.name[:80]}`: omitted an unmapped allow-only overwrite.')
                        continue
                    raise ValueError('A role or member permission overwrite could not be mapped.')
                result[destination] = value
            if me and not me.guild_permissions.administrator:
                bot_overwrite = discord.PermissionOverwrite.from_pair(
                    *result.get(me, discord.PermissionOverwrite()).pair())
                for permission in ('view_channel', 'read_message_history', 'manage_channels',
                                   'send_messages', 'attach_files', 'manage_webhooks'):
                    if getattr(me.guild_permissions, permission):
                        setattr(bot_overwrite, permission, True)
                result[me] = bot_overwrite
            return result

        category_map = {category_id: destination} if destination is not None else {}
        categories = [] if destination is not None or 'nocategories' in options else sorted((c for c in source_channels if c.type == discord.ChannelType.category), key=lambda c: c.position)
        for category in categories:
            if stopped():
                break
            matches = [c for c in target_channels if c.type == discord.ChannelType.category and c.name == category.name]
            if len(matches) == 1:
                category_map[category.id] = matches[0]
                continue
            if matches:
                issues.append(f'Category `{category.name[:80]}` has multiple matches.')
                continue
            try:
                permissions = await overwrites(category)
                if stopped():
                    break
                new = await target.create_category(category.name, overwrites=permissions, reason='Server structure clone')
                target_channels.append(new)
                category_map[category.id] = new
                counts[1] += 1
            except (discord.HTTPException, asyncio.TimeoutError, ValueError):
                issues.append(f'Could not safely create category `{category.name[:80]}`.')

        supported = {discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.voice,
                     discord.ChannelType.forum, discord.ChannelType.stage_voice}
        channels = [] if 'nochannels' in options else sorted((c for c in source_channels if c.type != discord.ChannelType.category), key=lambda c: c.position)
        for channel in channels:
            if stopped():
                break
            if channel.type not in supported:
                issues.append(f'Unsupported channel type for `{channel.name[:80]}`.')
                continue
            if channel.category_id and channel.category_id not in category_map and 'nocategories' not in options:
                issues.append(f'Could not map the category for `{channel.name[:80]}`.')
                continue
            category = category_map.get(channel.category_id)
            kind = channel.type
            if kind is discord.ChannelType.news and 'NEWS' not in getattr(target, 'features', ()):
                kind = discord.ChannelType.text
                issues.append(f'`{channel.name[:80]}`: announcements are unavailable; using a text channel.')
            matches = [c for c in target_channels if c.type == kind and c.name == channel.name
                       and c.category_id == (category.id if category else None)]
            if len(matches) == 1 and 'duplicates' not in options:
                mapped_channels.append((channel, matches[0]))
                continue
            if len(matches) > 1 and 'duplicates' not in options:
                issues.append(f'Channel `{channel.name[:80]}` has multiple matches.')
                continue
            try:
                kw = {'category': category, 'overwrites': await overwrites(channel), 'reason': 'Server structure clone'}
                if stopped():
                    break
                if kind in (discord.ChannelType.text, discord.ChannelType.news):
                    new = await target.create_text_channel(channel.name, topic=channel.topic, nsfw=channel.nsfw,
                        slowmode_delay=channel.slowmode_delay, news=kind is discord.ChannelType.news, **kw)
                elif kind is discord.ChannelType.forum:
                    new = await target.create_forum(channel.name, topic=channel.topic or '', nsfw=channel.nsfw,
                        slowmode_delay=channel.slowmode_delay, **kw)
                else:
                    create = target.create_stage_channel if kind is discord.ChannelType.stage_voice else target.create_voice_channel
                    new = await create(channel.name, bitrate=min(channel.bitrate, target.bitrate_limit),
                        user_limit=channel.user_limit, nsfw=channel.nsfw, **kw)
                target_channels.append(new)
                mapped_channels.append((channel, new))
                counts[2] += 1
            except (discord.HTTPException, asyncio.TimeoutError, ValueError):
                issues.append(f'Could not safely create channel `{channel.name[:80]}`.')
        return counts, issues, mapped_channels


async def setup(bot):
    await bot.add_cog(Clone(bot))
