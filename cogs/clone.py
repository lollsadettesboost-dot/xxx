"""Owner-controlled, additive copying of server structures."""
import asyncio
import hashlib
import io
import itertools
import json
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

from utils.components import AdminPanel, TextModal, _PanelContext, panel, row, send_confirm
from utils import clone_emojis, db
from utils.public_fetch import fetch_public, validate_url
from utils.ui import box, error, sep
from utils.webhook_snapshot import WebhookSnapshot

MEDIA_EXT = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif|png|jpg|jpeg|webp|heic)$', re.I)
VIDEO_EXT = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif)$', re.I)
URLS = re.compile(r'https?://[^\s<>"\')\]]+', re.I)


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
        for media in (item.image, item.video, getattr(item, 'thumbnail', None)):
            add(getattr(media, 'url', None))
    for url in URLS.findall(message.content or ''):
        add(url)
    return result


class ClonePanel(AdminPanel):
    ACTIONS = {
        'server': ('Full Server Clone', 'Copy roles, categories and channels to another server.', 'clone_server'),
        'category': ('Category + Videos', 'Clone one category and copy its videos into the matching channels.', 'category_setup'),
        'webhooks': ('Webhooks and messages', 'Copy incoming webhooks and replay their messages in another channel.', 'clone_webhooks'),
        'media': ('Single Channel Clone', 'Copy attachments and video links between two channels.', 'clone_media'),
        'paid': ('Distribute videos', 'Copy a server and alternate videos between two destination channels.', 'clone_paid'),
        'stop': ('Stop a clone', 'Stop a copy by its destination server or channel.', 'stop_media'),
        'hide': ('Hide channels', 'Hide a selection of channels from @everyone.', 'hide'),
        'unhide': ('Restore visibility', 'Restore visibility saved by the Hide action.', 'unhide'),
    }
    SERVER_PAIR = (('source', 'Source server', 'guild'), ('target', 'Destination server', 'guild'))
    CHANNEL_PAIR = (('source', 'Source channel', 'channel'), ('target', 'Destination channel', 'channel'))
    FIELDS = {
        'server': (*SERVER_PAIR, ('emoji_base', 'Emoji base name', 'emoji_base')),
        'category': (*SERVER_PAIR, ('category', 'Source category name or ID', 'category'),
                     ('destination', 'Existing destination category', 'optional_channel'),
                     ('naming', 'File naming', 'naming')),
        'webhooks': (*CHANNEL_PAIR, ('emoji_base', 'Emoji base name', 'emoji_base')),
        'media': (*CHANNEL_PAIR, ('naming', 'File naming', 'naming')),
        'paid': (*SERVER_PAIR, ('first', 'First destination channel', 'channel'),
                 ('second', 'Second destination channel', 'channel'), ('naming', 'File naming', 'naming')),
        'stop': (('target', 'Destination server or channel', 'either'),),
        'hide': (('target', 'Server', 'guild'), ('count', 'Channels to hide', 'count')),
        'unhide': (('target', 'Server', 'guild'),),
    }
    SERVER_OPTIONS = (
        ('Copy roles', 'noroles', True), ('Copy categories', 'nocategories', True),
        ('Copy channels', 'nochannels', True), ('Copy permissions', 'nopermissions', True),
        ('Copy media', 'messages', False), ('Copy webhooks and messages', 'webhooks', False),
        ('Copy and rename custom emojis', 'emojis', False),
        ('Create duplicate channels', 'duplicates', False),
    )

    def __init__(self, ctx, cog, *, action='server'):
        super().__init__(ctx)
        self.cog = cog
        self.action = action if action in self.ACTIONS else 'server'

    async def allowed(self, interaction):
        if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                not await self.cog.bot.is_owner(interaction.user)):
            await interaction.response.send_message('This workspace belongs to the bot owner who opened it.', ephemeral=True)
            return False
        return True

    async def entry(self):
        open_button = ui.Button(label='Open clone workspace', style=discord.ButtonStyle.primary)

        async def opened(i):
            if not await self.allowed(i):
                return
            previous = await self.cog.load_clone_settings(self.author_id, 'workspace')
            workspace = ClonePanel(self.ctx, self.cog, action=previous.get('action', 'server'))
            await i.response.send_message(view=await workspace.view(), ephemeral=True,
                                          allowed_mentions=discord.AllowedMentions.none())

        open_button.callback = opened
        return panel(ui.TextDisplay('### Setup Panel · owner only\nOpen your private workspace to choose what to copy. '
                                    'Settings are saved for next time.'), sep(), row(open_button))

    async def settings(self, action):
        saved = await self.cog.load_clone_settings(self.author_id, action)
        if action in ('server', 'category', 'paid'):
            saved.setdefault('source', str(self.guild_id))
        if action in ('media', 'webhooks') and isinstance(getattr(self.ctx, 'channel', None), discord.TextChannel):
            saved.setdefault('source', str(self.ctx.channel.id))
        if action in ('server', 'webhooks'):
            saved.setdefault('emoji_base', clone_emojis.DEFAULT_EMOJI_BASE)
        return saved

    @staticmethod
    def address(value, kind):
        if re.fullmatch(r'[0-9]{1,20}', value) and 0 < int(value) < 2**64:
            return str(int(value))
        if kind != 'guild' and (mention := re.fullmatch(r'<#([0-9]{1,20})>', value)):
            return ClonePanel.address(mention[1], kind)
        match = re.fullmatch(
            r'https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/channels/([0-9]{1,20})'
            r'(?:/([0-9]{1,20})(?:/[0-9]{1,20})?)?/?', value, re.I,
        )
        if match and (kind in ('guild', 'either') or match[2]):
            identifier = match[1] if kind == 'guild' else match[2] or match[1]
            return ClonePanel.address(identifier, kind)
        raise ValueError('Use a Discord ID or a Discord channel link.')

    @classmethod
    def clean_inputs(cls, fields, values):
        cleaned = {}
        for (key, label, kind), value in zip(fields, values):
            value = value.strip()
            try:
                if kind == 'naming':
                    settings = value.split()
                    if len(settings) > 5:
                        raise ValueError('Use prefix, mode, padding, start and extension.')
                    args = settings + ['liability', 'prefix', '2', '1', 'keep'][len(settings):]
                    value = ' '.join(map(str, media_naming(args[0], args[1], int(args[2]), int(args[3]), args[4])))
                elif kind == 'count':
                    value = value or '20'
                    if not value.isdigit() or not 1 <= int(value) <= 200:
                        raise ValueError('Use a number from 1 to 200.')
                    value = str(int(value))
                elif kind == 'emoji_base':
                    value = clone_emojis.emoji_base(value or clone_emojis.DEFAULT_EMOJI_BASE)
                elif kind == 'category':
                    if not value or len(value) > 100:
                        raise ValueError('Enter the category name or ID.')
                    if value.isdigit() or value.startswith(('<#', 'https://')):
                        value = cls.address(value, 'channel')
                elif value or kind != 'optional_channel':
                    value = cls.address(value, kind)
            except ValueError as exc:
                raise ValueError(f'{label}: {exc}') from None
            cleaned[key] = value
        return cleaned

    @classmethod
    def endpoint(cls, action, settings):
        required = {'guild', 'channel', 'either', 'category'}
        if action not in ('stop', 'hide', 'unhide') and settings.get('source') == settings.get('target'):
            if action != 'category' or not settings.get('destination') or settings['destination'] == settings.get('category'):
                return False
        return all(settings.get(k) for k, _, kind in cls.FIELDS[action] if kind in required)

    async def browse_category(self, interaction, key):
        if not await self.allowed(interaction):
            return
        current = await self.settings('category')
        source = key == 'source'
        title = 'Source' if source else 'Target'
        category_key = 'category' if source else 'destination'

        async def search(submission, values):
            if not await self.allowed(submission):
                return
            try:
                server_id = self.address(values[0].strip(), 'guild')
            except ValueError as exc:
                return await submission.response.send_message(str(exc), ephemeral=True)
            await submission.response.defer()
            guild = self.cog.bot.get_guild(int(server_id))
            if not await self.cog.structure_member_access(guild, self.author_id, destination=not source):
                return await submission.followup.send('Check server access and clone permissions.', ephemeral=True)
            try:
                channels = await guild.fetch_channels()
            except (discord.HTTPException, asyncio.TimeoutError):
                return await submission.followup.send('Could not load categories. Try again.', ephemeral=True)
            query = values[1].strip().casefold()
            matches = sorted((c for c in channels if c.type is discord.ChannelType.category and
                              (query in c.name.casefold() or query == str(c.id))), key=lambda c: c.position)
            if source and not matches:
                return await submission.followup.send('No categories match. Try another name or ID.', ephemeral=True)
            choices = [discord.SelectOption(label=c.name[:100], value=str(c.id), description=f'Category · {c.id}')
                       for c in matches[:25 if source else 24]]
            if not source:
                choices.insert(0, discord.SelectOption(label='Match or create by source name', value='auto'))
            menu = ui.Select(placeholder=f'Choose {title.lower()} category', options=choices)
            back = ui.Button(label='Back')

            async def select(i):
                if not await self.allowed(i):
                    return
                selected = menu.values[0]
                settings = await self.settings('category')
                settings.update({key: server_id, category_key: '' if selected == 'auto' else selected})
                await self.cog.save_clone_settings(self.author_id, 'category', settings)
                await i.response.edit_message(view=await self.view())

            async def cancel(i):
                if await self.allowed(i):
                    await i.response.edit_message(view=await self.view())

            menu.callback = select
            back.callback = cancel
            await submission.edit_original_response(view=panel(
                ui.TextDisplay(f'### {title} Category\nSelect a category. Search by name or ID to narrow the list.'),
                row(menu), row(back), timeout=600))

        await interaction.response.send_modal(TextModal(f'Clone · {title} Category', [
            ('Server ID or channel link', current.get(key, ''), False, True),
            ('Search categories by name or ID', '', False, False),
        ], search))

    async def run(self, interaction, callback, *args, **kwargs):
        if not await self.allowed(interaction):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        await callback(_PanelContext(self.ctx, interaction), *args, **kwargs)

    async def view(self):
        action = self.action
        label, description, method = self.ACTIONS[action]
        settings = await self.settings(action)
        select = ui.Select(placeholder='Choose an operation', options=[
            discord.SelectOption(label=name, description=hint, value=key, default=key == action)
            for key, (name, hint, _) in self.ACTIONS.items()
        ])

        async def choose(i):
            if await self.allowed(i):
                chosen = select.values[0]
                await self.cog.save_clone_settings(self.author_id, 'workspace', {'action': chosen})
                workspace = ClonePanel(self.ctx, self.cog, action=chosen)
                await i.response.edit_message(view=await workspace.view())

        select.callback = choose

        def open_editor(title, fields):
            async def edit(i):
                if not await self.allowed(i):
                    return
                current = await self.settings(action)
                inputs = [(field, current.get(key, ''), False, kind in ('guild', 'channel', 'either', 'category'),
                           'Category name or ID' if kind == 'category' else
                           'Discord ID or channel link' if kind in ('guild', 'channel', 'either', 'optional_channel') else
                           'prefix mode padding start extension' if kind == 'naming' else
                           clone_emojis.DEFAULT_EMOJI_BASE if kind == 'emoji_base' else '20')
                          for key, field, kind in fields]

                async def saved(submission, values):
                    if not await self.allowed(submission):
                        return
                    try:
                        updated = self.clean_inputs(fields, values)
                    except ValueError as exc:
                        return await submission.response.send_message(str(exc), ephemeral=True)
                    current_settings = await self.settings(action)
                    current_settings.update(updated)
                    await self.cog.save_clone_settings(self.author_id, action, current_settings)
                    await submission.response.edit_message(view=await self.view())

                await i.response.send_modal(TextModal(title, inputs, saved))

            return edit

        async def review(i):
            if not await self.allowed(i):
                return
            current = await self.settings(action)
            if not self.endpoint(action, current):
                return await i.response.send_message('Set the source and destination first.', ephemeral=True)
            args = [int(current[k]) for k, _, kind in self.FIELDS[action] if kind in ('guild', 'channel', 'either')]
            opts = {}
            if action in ('server', 'category', 'webhooks'):
                opts['options'] = current.get('options', '')
            if action == 'server':
                flags = opts['options'].split()
                if 'emojis' in flags:
                    flags.remove('emojis')
                    flags.append('emojis=' + current.get('emoji_base', clone_emojis.DEFAULT_EMOJI_BASE))
                    opts['options'] = ' '.join(flags)
            if (action == 'webhooks' and current.get('emoji_base') != clone_emojis.DEFAULT_EMOJI_BASE and
                    opts['options'] != 'profiles-only'):
                opts['options'] = ' '.join(filter(None, (opts['options'], f'emojis={current["emoji_base"]}')))
            if action == 'category':
                args.extend((current['category'], int(current['destination']) if current.get('destination') else None))
                if current.get('naming'):
                    prefix, mode, padding, start, ext = current['naming'].split()
                    opts['naming'] = (prefix, mode, int(padding), int(start), ext)
            if action == 'hide':
                args.append(int(current.get('count') or '20'))
            if action in ('media', 'paid') and current.get('naming'):
                prefix, mode, padding, start, ext = current['naming'].split()
                args.extend((prefix, mode, int(padding), int(start), ext))
            command = getattr(self.cog, method)
            callback = command.callback.__get__(self.cog) if isinstance(command, commands.Command) else command
            await self.run(i, callback, *args, **opts)

        field_defs = self.FIELDS[action]

        def display(key, kind):
            value = settings.get(key)
            if not value:
                return 'Not set'
            name = ''
            if kind in ('guild', 'channel', 'optional_channel', 'category') and value.isdigit():
                getter = getattr(self.cog.bot, 'get_guild' if kind == 'guild' else 'get_channel', None)
                obj = getter(int(value)) if getter else None
                if obj:
                    name = discord.utils.escape_markdown(discord.utils.escape_mentions(obj.name))[:110]
            identifier = value.replace('`', 'ˋ').replace('\n', ' ')
            return f'`{identifier}` · **{name}**' if name else f'`{identifier}`'

        details = [f'**Operation**\n**{label}**\n*{description}*']
        lookup = {key: kind for key, _, kind in field_defs}
        for key, label in (('source', 'Source'), ('target', 'Target')):
            if key in lookup:
                details.append(f'**{label}**\n{display(key, lookup[key])}')

        extra = []
        if action in ('server', 'category'):
            choices = (self.SERVER_OPTIONS if action == 'server' else
                       tuple(option for option in self.SERVER_OPTIONS if option[1] not in ('messages', 'nocategories', 'emojis')))
            current_opts = set(settings.get('options', '').split())
            options = ui.Select(placeholder='Choose what to include', min_values=0, max_values=len(choices),
                                options=[discord.SelectOption(label=name, value=key, default=default != (key in current_opts))
                                         for name, key, default in choices])

            async def configure(i):
                if not await self.allowed(i):
                    return
                current = await self.settings(action)
                selected = set(options.values)
                current['options'] = ' '.join(key for _, key, default in choices if (key in selected) != default)
                await self.cog.save_clone_settings(self.author_id, action, current)
                await i.response.edit_message(view=await self.view())

            options.callback = configure
            extra.append(row(options))
            active = [name for name, key, default in choices if default != (key in current_opts)]
            if action == 'category':
                active.append('Videos')
            if action in ('category', 'server') and 'duplicates' not in current_opts:
                active.append('Skip duplicates')
            details.append('**Clone options**\n' + (' · '.join(active) or 'None'))
            if action == 'server' and 'emojis' in current_opts:
                base = settings.get('emoji_base', clone_emojis.DEFAULT_EMOJI_BASE)
                details.append(f'**Emoji names**\n`{base}01` → `{base}02` *(preview)*')

        if action == 'webhooks':
            modes = {'all': 'All webhook messages', 'incoming-only': 'Mapped incoming messages only',
                     'profiles-only': 'Incoming webhook profiles only'}
            selected_mode = settings.get('options') or 'all'
            mode = ui.Select(placeholder='Choose how to copy webhooks', options=[
                discord.SelectOption(label=name, value=key, default=selected_mode == key)
                for key, name in modes.items()
            ])

            async def set_mode(i):
                if not await self.allowed(i):
                    return
                current = await self.settings(action)
                current['options'] = '' if mode.values[0] == 'all' else mode.values[0]
                await self.cog.save_clone_settings(self.author_id, action, current)
                await i.response.edit_message(view=await self.view())

            mode.callback = set_mode
            extra.append(row(mode))
            details.append('**Clone options**\n' + modes.get(selected_mode, modes['all']))
            if selected_mode != 'profiles-only':
                base = settings.get('emoji_base', clone_emojis.DEFAULT_EMOJI_BASE)
                details.append(f'**Emoji names for cross-server copies**\n`{base}01` → `{base}02` *(preview)*')

        if action in ('category', 'media', 'paid'):
            args = settings.get('naming', 'liability prefix 2 1 keep').split()
            rename = media_naming(args[0], args[1], int(args[2]), int(args[3]), args[4])
            examples = (media_filename(rename, n, '.mp4') for n in (0, 1))
            first, second = examples
            details.append(f'**Video rename**\n`{first}` → `{second}` *(preview)*')
        other = [(key, title, kind) for key, title, kind in field_defs if key not in ('source', 'target', 'naming', 'emoji_base')]
        if other:
            values = [f'{title}: {display(key, kind)}' for key, title, kind in other if settings.get(key)]
            details.append('**Extra param**\n' + ('\n'.join(values) or
                           ('*Required — press Source to choose the category.*' if action == 'category' else '*Optional.*')))

        controls = []
        for key, title in (('source', 'Source'), ('target', 'Target'), ('extra', 'Extra')):
            fields = [item for item in field_defs if (item[0] == key if key != 'extra'
                                                     else item[0] not in ('source', 'target'))]
            if fields:
                button = ui.Button(label=title, style=discord.ButtonStyle.secondary)
                if action == 'category' and key in ('source', 'target'):
                    async def browse(i, side=key):
                        await self.browse_category(i, side)
                    button.callback = browse
                else:
                    button.callback = open_editor(f'Clone · {title}', fields)
                controls.append(button)
        edit_button = ui.Button(label='Edit settings', style=discord.ButtonStyle.secondary)
        edit_button.callback = open_editor('Clone · Edit settings', field_defs)
        controls.append(edit_button)
        ready = self.endpoint(action, settings)
        run_button = ui.Button(label='Launch', style=discord.ButtonStyle.primary, disabled=not ready)
        run_button.callback = review
        controls.append(run_button)
        status = ('> **All set!** Press **Launch** to review.' if ready else
                  '> **Not ready** — fill in the required fields below.')
        instructions = ('Choose an **operation**, set **Source** and **Target**, then press **Launch**.'
                        if action not in ('stop', 'hide', 'unhide') else
                        'Choose an **operation** and set the **Target**, then press **Launch**.')
        return panel(ui.TextDisplay(f'### Setup Panel · owner only\n{instructions}\n\n{status}'),
                     ui.TextDisplay('\n\n'.join(details)), sep(), row(select), *extra, row(*controls),
                     ui.TextDisplay('-# Liability · Setup Panel · Settings saved for next time'), timeout=600)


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
    messages_via_replay: int = 0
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
        if self.messages_via_replay:
            messages += f'\n**{self.messages_via_replay}** republished through Liability Replay.'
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
            CREATE TABLE IF NOT EXISTS clone_webhook_replay (
                target_channel INTEGER PRIMARY KEY, target_hook INTEGER
            );
            CREATE TABLE IF NOT EXISTS clone_panel_settings (
                owner_id INTEGER NOT NULL, action TEXT NOT NULL, settings TEXT NOT NULL,
                PRIMARY KEY (owner_id, action)
            );
        """)
        await db.conn.executescript(clone_emojis.EMOJI_MAP_SCHEMA)
        await db.conn.commit()

    async def load_clone_settings(self, owner_id, action):
        record = await db.fetchone('SELECT settings FROM clone_panel_settings WHERE owner_id=? AND action=?',
                                   owner_id, action)
        return json.loads(record[0]) if record else {}

    async def save_clone_settings(self, owner_id, action, settings):
        await db.execute('INSERT INTO clone_panel_settings VALUES (?,?,?) '
                         'ON CONFLICT (owner_id,action) DO UPDATE SET settings=excluded.settings',
                         owner_id, action, json.dumps(settings))

    def lock_for(self, guild_id):
        return self.locks.setdefault(guild_id, asyncio.Lock())

    @commands.group(name='clone', invoke_without_command=True, case_insensitive=True, hidden=True)
    @commands.is_owner()
    async def clone(self, ctx):
        """Copy server structures without deleting the destination's existing objects."""
        if ctx.guild:
            return await ctx.send(view=await ClonePanel(ctx, self).entry())
        await ctx.send(view=box(ui.TextDisplay('### Clone\n`clone server <source server ID> <target server ID> [options]`\n'
                                              '`clone category <source server ID> <target server ID> <category ID> [target category ID] [webhooks]`\n'
                                              '`clone webhooks <source channel ID> <target channel ID> [profiles-only|incoming-only] [emojis=base]`\n'
                                              '`clone media <source channel ID> <target channel ID> [prefix mode padding start extension]`\n'
                                              '`clone paid <source server ID> <target server ID> <target channel 1 ID> <target channel 2 ID> [prefix mode padding start extension]`\n'
                                              '`clone stop <target server or channel ID>`\n'
                                              '`clone hide <server ID> [count]` · `clone unhide <server ID>`\n'
                                              '-# Options: noroles, nocategories, nochannels, nopermissions, duplicates, messages, webhooks, emojis[=base]. '
                                              'Rename modes: prefix, numbered, replace, suffix. Extensions: keep, mp4, mov, webm. Confirmation is required.')))

    @clone.command(name='server')
    @commands.is_owner()
    async def clone_server(self, ctx, source_id: int, target_id: int, *, options: str = ''):
        selected = set()
        emoji_prefix = None
        allowed = {'noroles', 'nocategories', 'nochannels', 'nopermissions', 'duplicates', 'messages', 'webhooks'}
        for item in options.split():
            key, separator, value = item.partition('=')
            if key.lower() == 'emojis':
                if emoji_prefix is not None:
                    return await ctx.send(view=error('Choose one emoji base name.'))
                try:
                    emoji_prefix = clone_emojis.emoji_base(value if separator else clone_emojis.DEFAULT_EMOJI_BASE)
                except ValueError as exc:
                    return await ctx.send(view=error(str(exc)))
            elif item.lower() in allowed:
                selected.add(item.lower())
            else:
                return await ctx.send(view=error('Options: noroles, nocategories, nochannels, nopermissions, '
                                                 'duplicates, messages, webhooks, emojis[=base].'))
        await self.confirm_clone(ctx, source_id, target_id, None, selected, emoji_prefix=emoji_prefix)

    async def copy_emojis(self, source, target, prefix, user_id, stop):
        return await clone_emojis.copy_emojis(source, target, prefix, user_id, stop, timeout=self.media_timeout)

    @clone.command(name='category')
    @commands.is_owner()
    async def clone_category(self, ctx, source_id: int, target_id: int, category_id: int,
                             target_category_id: Optional[int] = None, *, options: str = ''):
        selected = set(options.lower().split())
        if selected - {'webhooks'}:
            return await ctx.send(view=error('The available category option is webhooks.'))
        await self.confirm_clone(ctx, source_id, target_id, category_id, selected, target_category_id=target_category_id)

    async def category_setup(self, ctx, source_id, target_id, category, target_category_id=None, *,
                             options='', naming=None):
        """Resolve the source panel's category field and launch the regular confirmed clone."""
        selected = set(options.lower().split())
        if selected - {'noroles', 'nochannels', 'nopermissions', 'duplicates', 'webhooks'}:
            return await ctx.send(view=error('Invalid category clone options.'))
        if str(category).isdigit():
            category_id = int(category)
        else:
            source, target = self.bot.get_guild(source_id), self.bot.get_guild(target_id)
            if not await self.structure_access(source, target, ctx.author.id, same_server=target_category_id is not None):
                return await ctx.send(view=error('You and I need Manage Channels in both servers and Manage Roles in the destination.'))
            try:
                categories = await source.fetch_channels()
            except (discord.HTTPException, asyncio.TimeoutError):
                return await ctx.send(view=error('Could not read the source categories.'))
            matches = [channel.id for channel in categories if channel.type is discord.ChannelType.category and
                       channel.name.casefold() == category.casefold()]
            if len(matches) != 1:
                return await ctx.send(view=error('Use a category ID or a unique source category name.'))
            category_id = matches[0]
        await self.confirm_clone(ctx, source_id, target_id, category_id, selected,
                                 target_category_id=target_category_id, naming=naming)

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

    async def copy_webhooks(self, source, target, *, user_id=None, stop=None, history=False, include_unmapped=False,
                            emoji_map=None, target_emoji_ids=None):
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
        if history and (mapped or include_unmapped) and (stop is None or not stop.is_set()):
            if getattr(source, 'history', None) is None or isinstance(target, discord.ForumChannel):
                result.note('messages_failed', 'Forum posts and threads are not included in webhook history')
            elif user_id is not None and not await self.webhook_access(source, target, user_id, history=True):
                result.note('messages_failed', 'History access or destination send permission missing')
            else:
                async def resolve_replay_hook():
                    return await self.replay_webhook(target, existing)

                if emoji_map is None:
                    emoji_map = await clone_emojis.stored_emoji_map(getattr(source, 'guild', None),
                                                                   getattr(target, 'guild', None))
                await self.replay_webhook_messages(source, target, mapped, result, user_id=user_id, stop=stop,
                                                   replay_hook=resolve_replay_hook if include_unmapped else None,
                                                   emoji_map=emoji_map, target_emoji_ids=target_emoji_ids)
        return result

    @staticmethod
    async def replay_webhook(target, existing):
        """Reuse only a replay webhook created and recorded by Liability."""
        row = await db.fetchone('SELECT target_hook FROM clone_webhook_replay WHERE target_channel=?', target.id)
        if row is not None:
            if row[0] is None:
                raise ValueError('Previous replay webhook creation is unconfirmed')
            if row[0] in existing:
                return existing[row[0]]
            await db.execute('DELETE FROM clone_webhook_replay WHERE target_channel=? AND target_hook=?',
                             target.id, row[0])
        if len(existing) >= 15:
            raise ValueError('Destination webhook limit reached')
        async with db.transaction() as conn:
            async with conn.execute('INSERT OR IGNORE INTO clone_webhook_replay (target_channel) VALUES (?)',
                                    (target.id,)) as cursor:
                if cursor.rowcount != 1:
                    raise ValueError('Another clone reserved the replay webhook')
        try:
            hook = await target.create_webhook(name='Liability Replay', reason='Replay public webhook messages')
        except (discord.HTTPException, ValueError) as exc:
            if isinstance(exc, ValueError) or 400 <= exc.status < 500:
                await db.execute('DELETE FROM clone_webhook_replay WHERE target_channel=? AND target_hook IS NULL',
                                 target.id)
            raise
        await db.execute('UPDATE clone_webhook_replay SET target_hook=? WHERE target_channel=?', hook.id, target.id)
        existing[hook.id] = hook
        return hook

    async def replay_webhook_messages(self, source, target, mapped, result, *, user_id=None, stop=None, replay_hook=None,
                                      emoji_map=None, target_emoji_ids=None):
        def stopped():
            return stop is not None and stop.is_set()

        fallback = None
        fallback_unavailable = False
        try:
            limit = min(25 * 1024 * 1024, getattr(getattr(target, 'guild', None), 'filesize_limit', 25 * 1024 * 1024))
            async for message in source.history(limit=None, oldest_first=True):
                if stopped():
                    break
                if message.webhook_id is None:
                    continue
                hook = mapped.get(message.webhook_id)
                remapped = hook is None or (isinstance(hook, discord.Webhook) and hook.token is None)
                if remapped and replay_hook is None:
                    result.messages_unmapped += 1
                    continue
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
                                                           download=fetch_public, emoji_map=emoji_map,
                                                           target_emoji_ids=target_emoji_ids)
                    if stopped():
                        break
                    if user_id is not None and not await self.webhook_access(
                        source, target, user_id, history=True, files=bool(snapshot.files)
                    ):
                        result.note('messages_failed', 'Permissions changed or destination cannot attach files')
                        continue
                    if stopped():
                        break
                    if remapped:
                        if not fallback_unavailable and fallback is None:
                            try:
                                fallback = await replay_hook()
                            except (discord.HTTPException, ValueError, OSError, asyncio.TimeoutError):
                                fallback_unavailable = True
                            if fallback is not None and user_id is not None and not await self.webhook_access(
                                source, target, user_id, history=True, files=bool(snapshot.files)
                            ):
                                result.note('messages_failed', 'History permissions changed; stopped copying messages')
                                break
                        if fallback is None:
                            result.note('messages_failed', 'Liability Replay webhook unavailable; check permissions and channel limits')
                            continue
                        if stopped():
                            break
                        # The replacement is intentionally identifiable as Liability.
                        snapshot.options.pop('username', None)
                        snapshot.options.pop('avatar_url', None)
                        hook = fallback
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
                    result.messages_via_replay += int(remapped)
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
        option = ''
        emoji_prefix = None
        for arg in options.split():
            key, sep, value = arg.partition('=')
            if key.lower() == 'emojis' and sep and emoji_prefix is None:
                try:
                    emoji_prefix = clone_emojis.emoji_base(value)
                except ValueError as exc:
                    return await ctx.send(view=error(str(exc)))
            elif not option and arg.lower() in ('profiles-only', 'incoming-only'):
                option = arg.lower()
            else:
                return await ctx.send(view=error('Options: profiles-only, incoming-only, emojis=<base>.'))
        source, target = self.bot.get_channel(source_id), self.bot.get_channel(target_id)
        access_error = 'You and I need Manage Webhooks and channel access in both channels.'
        if not await self.webhook_access(source, target, ctx.author.id):
            return await ctx.send(view=error(access_error))
        history = option != 'profiles-only' and isinstance(source, discord.TextChannel) and isinstance(target, discord.TextChannel)
        include_unmapped = history and option != 'incoming-only'
        if history and not await self.webhook_access(source, target, ctx.author.id, history=True):
            return await ctx.send(view=error('We also need Read Message History in the source and Send Messages in the destination.'))
        transfer_emojis = history and source.guild.id != target.guild.id
        emoji_error = 'You and I need Manage Expressions in both servers to replace source emoji references.'
        if transfer_emojis and not await clone_emojis.emoji_access(source.guild, target.guild, ctx.author.id):
            return await ctx.send(view=error(emoji_error))
        emoji_prefix = emoji_prefix or clone_emojis.DEFAULT_EMOJI_BASE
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
                    copied_emojis = None
                    replay_emoji_map = None
                    if transfer_emojis:
                        await self.update_progress(progress, '### Webhook Clone\nCopying custom emojis…')
                        copied_emojis = await self.copy_emojis(source.guild, target.guild, emoji_prefix, interaction.user.id, stop)
                        if stop.is_set() or copied_emojis.destination_ids is None:
                            title = 'Webhook clone stopped' if stop.is_set() else 'Webhook messages were not copied'
                            return await self.update_progress(progress, f'### {title}\n{copied_emojis.summary()}')
                        if not await clone_emojis.emoji_access(source.guild, target.guild, interaction.user.id):
                            return await self.update_progress(progress, emoji_error + ' Webhook messages were not copied.')
                        saved = await clone_emojis.stored_emoji_map(source.guild, target.guild)
                        replay_emoji_map = {source_id: emoji for source_id, emoji in saved.items()
                                            if emoji.id in copied_emojis.destination_ids}
                        replay_emoji_map.update(copied_emojis.mapping)
                    if stop.is_set():
                        return await self.update_progress(progress, 'Webhook clone stopped before replay.')
                    result = await self.copy_webhooks(
                        source, target, user_id=interaction.user.id, stop=stop, history=history, include_unmapped=include_unmapped,
                        emoji_map=replay_emoji_map,
                        target_emoji_ids=copied_emojis.destination_ids if copied_emojis else None,
                    )
                    title = 'Webhook clone stopped' if stop.is_set() else 'Webhook clone finished'
                    summary = f'### {title}\n{result.summary()}'
                    if copied_emojis is not None:
                        summary += '\n### Emojis\n' + copied_emojis.summary()
                    await self.update_progress(progress, summary)
            except (discord.HTTPException, asyncio.TimeoutError):
                if progress:
                    await self.update_progress(progress, 'Discord could not complete the clone. You can retry it.')
            finally:
                if self.media_stops.get(target.id) is stop:
                    self.media_stops.pop(target.id, None)

        note = (' This replays webhook messages into the destination, including supported embeds '
                'and layouts, with mentions turned off. Verify who can view the destination first.' if history else
                ' This copies profiles only. Webhook history is supported for text and announcement channels.')
        if transfer_emojis:
            note += (f' Custom emojis are copied first as `{emoji_prefix}01`, etc. '
                     'References without a destination emoji are removed or displayed as plain text. '
                     'Messages already copied keep their existing content.')
        if include_unmapped:
            note += ' Messages from excluded or deleted webhooks are republished as Liability Replay.'
        elif history:
            note += ' Only messages from mapped incoming webhooks are included.'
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
            if not actor_now or not await self.bot.is_owner(interaction.user) or started:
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
            await interaction.edit_original_response(content=None, embed=None, view=box(ui.TextDisplay(f'Hidden **{changed}** channels · **{failed}** skipped or uncertain. Use `clone unhide {guild.id}` to restore their previous visibility.')))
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
            if not actor_now or not await self.bot.is_owner(interaction.user) or started:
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
            await interaction.edit_original_response(content=None, embed=None, view=box(ui.TextDisplay(f'Restored **{changed}** channels · **{failed}** skipped.')))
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
                         skip_replayed_webhooks=False, sequence=None):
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
                index = next(sequence) if sequence is not None else ordinal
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
                    upload = discord.File(io.BytesIO(data), filename=media_filename(naming, index, extension))
                    try:
                        if await self.post_media(target, checkpoint, file=upload):
                            copied += 1
                    finally:
                        upload.close()
                except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.HTTPException):
                    failed += 1
        return copied, linked, failed, False

    async def structure_member_access(self, guild, user_id, *, destination=False):
        if guild is None or not guild.me:
            return False
        try:
            actor = await guild.fetch_member(user_id)
        except (discord.HTTPException, asyncio.TimeoutError):
            return False
        return all(member.guild_permissions.manage_channels and
                   (not destination or member.guild_permissions.manage_roles) for member in (actor, guild.me))

    async def structure_access(self, source, target, user_id, *, same_server=False):
        if source is None or target is None:
            return False
        if source.id == target.id:
            return same_server and await self.structure_member_access(target, user_id, destination=True)
        return (await self.structure_member_access(source, user_id) and
                await self.structure_member_access(target, user_id, destination=True))

    async def confirm_clone(self, ctx, source_id, target_id, category_id, options=frozenset(), *, target_category_id=None, naming=None,
                            emoji_prefix=None):
        source, target = self.bot.get_guild(source_id), self.bot.get_guild(target_id)
        same_server = source is not None and target is not None and source.id == target.id
        if same_server and category_id is not None and (target_category_id is None or target_category_id == category_id):
            return await ctx.send(view=error('Choose a different, existing target category in this server.'))
        allow_same_server = category_id is not None and target_category_id is not None
        access_error = 'You and I need Manage Channels in both servers and Manage Roles in the destination.'
        emoji_error = 'You and I need Manage Expressions in both servers to copy emojis.'
        if not await self.structure_access(source, target, ctx.author.id, same_server=allow_same_server):
            return await ctx.send(view=error(access_error))
        if emoji_prefix and not await clone_emojis.emoji_access(source, target, ctx.author.id):
            return await ctx.send(view=error(emoji_error))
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
                    if not await self.structure_access(source, target, interaction.user.id, same_server=allow_same_server):
                        started = False
                        return await self.update_progress(progress, access_error)
                    if emoji_prefix and not await clone_emojis.emoji_access(source, target, interaction.user.id):
                        started = False
                        return await self.update_progress(progress, emoji_error)
                    counts, problems, channels = await self.copy_structure(
                        source, target, category_id, options=options, target_category_id=target_category_id, stop=stop)
                    copied_emojis = None
                    if emoji_prefix and not stop.is_set():
                        await self.update_progress(progress, '### Server Clone\nCopying custom emojis…')
                        copied_emojis = await self.copy_emojis(source, target, emoji_prefix, interaction.user.id, stop)
                    replay_emoji_map = {}
                    if 'webhooks' in options and not stop.is_set():
                        replay_emoji_map = await clone_emojis.stored_emoji_map(source, target)
                        if copied_emojis is not None:
                            replay_emoji_map.update(copied_emojis.mapping)
                    media_count = media_linked = media_failed = 0
                    media = category_id is not None or 'messages' in options
                    hook_results = WebhookCopy()
                    sequence = itertools.count() if category_id is not None else None
                    last_update = -float('inf')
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
                                                                     user_id=interaction.user.id, stop=stop, history=text_channel,
                                                                     include_unmapped=text_channel,
                                                                     emoji_map=replay_emoji_map)
                                except (discord.HTTPException, asyncio.TimeoutError):
                                    hook_results.note('failed', 'Could not list channel webhooks')
                                else:
                                    for key in ('created', 'present', 'skipped', 'failed', 'messages', 'messages_present',
                                                'messages_failed', 'messages_adjusted', 'messages_unmapped', 'messages_via_replay'):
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
                            if category_id is not None and time.monotonic() - last_update >= 5:
                                await self.update_progress(progress, '### Category + Videos\nScanning **#' +
                                                           discord.utils.escape_markdown(source_channel.name)[:100] +
                                                           '** for videos…')
                                last_update = time.monotonic()
                            uploaded, linked, failed, stopped = await self.copy_media(
                                source_channel, target_channel, interaction.user.id, 'liability', stop,
                                video_only=category_id is not None, skip_replayed_webhooks='webhooks' in options,
                                naming=naming, sequence=sequence)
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
                    if copied_emojis is not None:
                        text += '\n### Emojis\n' + copied_emojis.summary()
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
                      if category_id is not None or 'messages' in options else
                      '' if 'webhooks' in options else ' No messages are copied by this operation.')
        if 'nopermissions' in options:
            media_note += ' Permissions will not be copied, which can make channels visible to more people.'
        if options:
            media_note += ' Options: ' + ', '.join(sorted(options)) + '.'
        if 'webhooks' in options:
            media_note += ' Incoming webhook profiles and webhook messages will be copied where permissions allow. Excluded profiles use Liability Replay for their messages. Check destination visibility.'
        if emoji_prefix:
            media_note += (f' Custom emojis will be copied with names such as `{emoji_prefix}01`. '
                           'Previously copied emojis keep their names. Webhook history uses the new IDs.')
        if target_category_id is not None:
            media_note += f' Channels will go into target category `{target_category_id}`.'
        await send_confirm(ctx, f'Copy structure from **{name1}** to **{name2}**? Existing matching roles and channels will be reused.'
                           + media_note, 'Start Clone', confirm, 'Clone cancelled.')

    async def copy_structure(self, source, target, category_id=None, *, options=frozenset(), target_category_id=None, stop=None):
        """Copy roles and channels, failing closed on unmapped overwrites."""
        same_server = source.id == target.id
        if same_server and (category_id is None or target_category_id is None or category_id == target_category_id):
            raise ValueError('Choose a different, existing target category in this server.')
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
            if same_server:
                mapped_roles[role.id] = role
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
