"""Additional ticket panels with separate support teams and inactivity handling."""
import asyncio
import datetime
import hashlib
import inspect
import json
import logging
import re
import time
import weakref
from contextlib import asynccontextmanager, suppress

import discord
from discord import ui
from discord.ext import commands, tasks

from cogs.tickets import is_support
from utils import db, transcript
from utils.components import TextModal, send_confirm
from utils.ticketclose import ClosedTicket, TicketCloseError, close_or_report, close_result_view, owner_overwrite, set_owner_overwrite
from utils.ticketlocks import next_ticket_number, open_ticket_channels, ticket_open_lock
from utils.legacy_ticket import closed_ticket_topic, legacy_panel_id
from utils.ui import ACCENT, box, error, neutral_box, success

STYLES = {'primary': discord.ButtonStyle.primary, 'secondary': discord.ButtonStyle.secondary,
          'success': discord.ButtonStyle.success, 'danger': discord.ButtonStyle.danger}
MAX_DELETION_ATTEMPTS = 5
PAUSED_DELETION_DUE = 2**63 - 1


def initial_panel():
    return {'name': 'Support', 'description': 'Click below to open a ticket.', 'label': 'Open a Ticket',
            'emoji': '', 'style': 'success', 'parent': None, 'transcript': None, 'panel_channel': None,
            'categories': [], 'roles': [], 'closed_parent': None, 'max_open': 1,
            'auto_pin': False, 'claims': True, 'delete_delay': 0,
            'name_format': 'number', 'padding': 4, 'placeholder': 'Choose a ticket category', 'mode': 'auto',
            'welcome_message': 'Hello {user}, support will be with you shortly.'}


def category_version(data):
    """Bind a published control to its category ordering and labels."""
    encoded = json.dumps(data.get('categories', []), ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


def parse_delay(value):
    match = re.fullmatch(r'(\d{1,6})\s*([smhd]?)', value.strip().lower())
    if not match:
        raise ValueError('Use a delay such as 0s, 5m or 1h.')
    seconds = int(match.group(1)) * {'': 1, 's': 1, 'm': 60, 'h': 3600, 'd': 86400}[match.group(2)]
    if seconds > 604800:
        raise ValueError('The maximum delete delay is 7 days.')
    return seconds


def channel_name(data, number, member):
    if data.get('name_format', 'number') == 'username':
        name = re.sub(r'[^\w-]+', '-', str(member.name).lower(), flags=re.UNICODE).strip('-') or str(member.id)
        return f'ticket-{name}'[:100]
    return f'ticket-{number:0{data.get("padding", 4)}d}'


def parse_id(value, kind):
    value = value.strip()
    prefix = {'channel': '#', 'role': '@&'}[kind]
    match = re.fullmatch(r'<'+re.escape(prefix)+r'(\d+)>|(\d+)', value)
    if not match:
        raise ValueError(f'Enter a valid {kind} ID or mention.')
    number = int(match.group(1) or match.group(2))
    if not 0 < number <= 2**63 - 1:
        raise ValueError(f'Enter a valid {kind} ID or mention.')
    return number


def parse_ids(value):
    values = [part for part in re.split(r'[\s,]+', value.strip()) if part]
    if len(values) > 20:
        raise ValueError('Choose at most 20 role IDs or mentions.')
    return list(dict.fromkeys(parse_id(part, 'role') for part in values))


async def resolve_channel(guild, channel_id):
    if not channel_id:
        return None
    channel = guild.get_channel(channel_id)
    if channel is None and hasattr(guild, 'fetch_channel'):
        try:
            channel = await guild.fetch_channel(channel_id)
        except (discord.HTTPException, discord.InvalidData, asyncio.TimeoutError):
            return None
    return channel


async def resolve_roles(guild, ids):
    roles = {role_id: guild.get_role(role_id) for role_id in ids}
    if any(role is None for role in roles.values()) and hasattr(guild, 'fetch_roles'):
        try:
            fetched = {role.id: role for role in await guild.fetch_roles()}
        except (discord.HTTPException, asyncio.TimeoutError):
            return roles
        roles.update({role_id: fetched.get(role_id) for role_id, role in roles.items() if role is None})
    return roles


class PanelWizard(ui.LayoutView):
    def __init__(self, cog, ctx, data=None, panel_id=None):
        super().__init__(timeout=600)
        self.cog, self.author_id, self.guild_id = cog, ctx.author.id, ctx.guild.id
        self.data, self.panel_id = {**initial_panel(), **(data or {})}, panel_id
        self.busy = False
        self.message = None
        self.render()

    async def update_modal(self, interaction):
        if interaction.message:
            await interaction.response.edit_message(view=self)
        elif self.message:
            await interaction.response.defer()
            await self.message.edit(view=self)
        else:
            await interaction.response.send_message('Panel setup expired. Open it again.', ephemeral=True)

    async def guard(self, interaction):
        if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                not interaction.user.guild_permissions.administrator):
            await interaction.response.send_message('This panel belongs to its administrator.', ephemeral=True)
            return False
        if self.busy:
            await interaction.response.send_message('The panel is already being saved.', ephemeral=True)
            return False
        return True

    def render(self):
        self.clear_items()
        data = self.data
        parent = f'<#{data["parent"]}>' if data['parent'] else 'Not set'
        log = f'<#{data["transcript"]}>' if data['transcript'] else 'Not set'
        panel_channel = f'<#{data["panel_channel"]}>' if data['panel_channel'] else 'Not set'
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(data['name']))
        label = discord.utils.escape_mentions(discord.utils.escape_markdown(data['label']))
        text = (f'### Ticket Panel Setup\n**Name:** {name}\n'
                f'**Button:** {label} · {data["style"]}\n'
                f'**Ticket category:** {parent}\n'
                f'**Transcript channel:** {log}\n'
                f'**Panel channel:** {panel_channel}\n'
                f'**Support roles:** {len(data["roles"])} · **Ticket categories:** {len(data["categories"])}\n'
                '-# Inactive tickets are kept unless a transcript destination is configured.')
        first, second = ui.ActionRow(), ui.ActionRow()
        for label, callback in [('Details', self.details), ('Channels', self.channels), ('Support Roles', self.roles), ('Categories', self.categories), ('Messages', self.messages)]:
            button = ui.Button(label=label, style=discord.ButtonStyle.secondary)
            button.callback = callback
            first.add_item(button)
        save = ui.Button(label='Save', style=discord.ButtonStyle.success)
        save.callback = self.save
        cancel = ui.Button(label='Cancel', style=discord.ButtonStyle.danger)
        cancel.callback = self.cancel
        second.add_item(save)
        second.add_item(cancel)
        for label, callback in [('Behaviour', self.behaviour), ('Display', self.display), ('Select Channels', self.select_channels)]:
            button = ui.Button(label=label, style=discord.ButtonStyle.secondary)
            button.callback = callback
            second.add_item(button)
        self.add_item(ui.Container(ui.TextDisplay(text), first, second, accent_colour=ACCENT))

    async def details(self, interaction):
        if not await self.guard(interaction):
            return
        d = self.data
        async def submit(i, values):
            if not await self.guard(i):
                return
            name, label, description, emoji, style = (value.strip() for value in values)
            style = style.lower()
            if not name or not (label or emoji) or len(name) > 256 or len(label) > 80 or len(description) > 3500 or style not in STYLES or len(emoji) > 200:
                return await i.response.send_message('Check the name, label, description, emoji and button style.', ephemeral=True)
            if emoji:
                try:
                    discord.PartialEmoji.from_str(emoji)
                except (TypeError, ValueError):
                    return await i.response.send_message('Invalid emoji.', ephemeral=True)
            self.data.update(name=name, label=label, description=description, emoji=emoji, style=style)
            self.render()
            await self.update_modal(i)
        fields = [('Panel name', d['name'], False, True, None, 256), ('Button label', d['label'], False, False, None, 80),
                  ('Description', d['description'], True, False, None, 3500), ('Button emoji (optional)', d['emoji'], False, False, None, 200),
                  ('Style: primary, secondary, success, danger', d['style'], False, True, None, 20)]
        await interaction.response.send_modal(TextModal('Panel Details', fields, submit))

    async def channels(self, interaction):
        if not await self.guard(interaction):
            return
        d = self.data
        async def submit(i, values):
            if not await self.guard(i):
                return
            vals = []
            for raw in values:
                raw = raw.strip()
                try:
                    vals.append(parse_id(raw, 'channel') if raw else None)
                except ValueError as exc:
                    return await i.response.send_message(str(exc), ephemeral=True)
            parent, log, panel_channel, closed_parent = [await resolve_channel(i.guild, value) for value in vals]
            if ((vals[0] and not isinstance(parent, discord.CategoryChannel)) or
                    (vals[1] and not isinstance(log, discord.TextChannel)) or
                    (vals[2] and not isinstance(panel_channel, discord.TextChannel)) or
                    (vals[3] and not isinstance(closed_parent, discord.CategoryChannel))):
                return await i.response.send_message('Choose channels from this server with the requested types.', ephemeral=True)
            self.data.update(parent=vals[0], transcript=vals[1], panel_channel=vals[2], closed_parent=vals[3])
            self.render()
            await self.update_modal(i)
        fields = [('Ticket category ID (optional)', str(d['parent'] or ''), False, False, None, 22),
                  ('Transcript channel ID (optional)', str(d['transcript'] or ''), False, False, None, 22),
                  ('Panel channel ID (optional)', str(d['panel_channel'] or ''), False, False, None, 22),
                  ('Closed category ID (optional)', str(d['closed_parent'] or ''), False, False, None, 22)]
        await interaction.response.send_modal(TextModal('Panel Channels', fields, submit))

    async def select_channels(self, interaction):
        if 'required' not in inspect.signature(ui.ChannelSelect).parameters:
            return await self.channels(interaction)
        if not await self.guard(interaction):
            return
        wizard = self

        class ChannelModal(ui.Modal, title='Panel Categories & Channels'):
            def __init__(self):
                super().__init__()
                self.selectors = []
                for key, label, kind in (
                    ('panel_channel', 'Panel Channel', discord.ChannelType.text),
                    ('transcript', 'Log Channel', discord.ChannelType.text),
                    ('parent', 'Default Category', discord.ChannelType.category),
                    ('closed_parent', 'Closed Category', discord.ChannelType.category),
                ):
                    types = [kind, discord.ChannelType.news] if kind == discord.ChannelType.text else [kind]
                    select = ui.ChannelSelect(channel_types=types, required=False, min_values=0, max_values=1,
                                              default_values=[discord.Object(id=wizard.data[key], type=discord.abc.GuildChannel)] if wizard.data[key] else [])
                    self.selectors.append((key, select, kind))
                    self.add_item(ui.Label(text=label, component=select))

            async def on_submit(self, i):
                if not await wizard.guard(i):
                    return
                values = {}
                for key, select, kind in self.selectors:
                    value = select.values[0].id if select.values else None
                    channel = await resolve_channel(i.guild, value)
                    expected = discord.CategoryChannel if kind == discord.ChannelType.category else discord.TextChannel
                    if value and not isinstance(channel, expected):
                        return await i.response.send_message('Choose channels from this server with the requested types.', ephemeral=True)
                    values[key] = value
                wizard.data.update(values)
                wizard.render()
                await wizard.update_modal(i)

        await interaction.response.send_modal(ChannelModal())

    async def behaviour(self, interaction):
        if not await self.guard(interaction):
            return
        wizard = self
        class BehaviourModal(ui.Modal, title='Panel Behaviour Settings'):
            def __init__(self):
                super().__init__()
                self.delay = ui.TextInput(default=str(wizard.data['delete_delay']) + 's', max_length=12)
                self.maximum = ui.TextInput(default=str(wizard.data['max_open']), max_length=2)
                def toggle(value):
                    if hasattr(ui, 'Checkbox'):
                        return ui.Checkbox(default=value)
                    return ui.Select(options=[
                        discord.SelectOption(label='Enabled', value='1', default=bool(value)),
                        discord.SelectOption(label='Disabled', value='0', default=not value),
                    ])
                self.pin = toggle(wizard.data['auto_pin'])
                self.claims = toggle(wizard.data['claims'])
                self.add_item(ui.Label(text='Delete Delay', component=self.delay, description='Time before a deleted ticket is removed'))
                self.add_item(ui.Label(text='Maximum Open Tickets', component=self.maximum, description='Concurrent tickets per member'))
                self.add_item(ui.Label(text='Auto-Pin Controls', component=self.pin))
                self.add_item(ui.Label(text='Claims Enabled', component=self.claims))

            async def on_submit(self, i):
                if not await wizard.guard(i):
                    return
                def selected(control):
                    if isinstance(control, ui.Select):
                        if len(control.values) != 1 or control.values[0] not in ('0', '1'):
                            raise ValueError('Choose whether each setting is enabled.')
                        return control.values[0] == '1'
                    return control.value
                try:
                    delay, maximum = parse_delay(self.delay.value), int(self.maximum.value)
                    if not 1 <= maximum <= 25:
                        raise ValueError('The limit must be between 1 and 25.')
                    auto_pin, claims = selected(self.pin), selected(self.claims)
                except ValueError as exc:
                    return await i.response.send_message(str(exc), ephemeral=True)
                wizard.data.update(delete_delay=delay, max_open=maximum, auto_pin=auto_pin, claims=claims)
                wizard.render()
                await wizard.update_modal(i)
        await interaction.response.send_modal(BehaviourModal())

    async def display(self, interaction):
        if not await self.guard(interaction):
            return
        wizard = self
        class DisplayModal(ui.Modal, title='Panel Display Settings'):
            def __init__(self):
                super().__init__()
                self.format = ui.Select(options=[discord.SelectOption(label=label, value=value, default=wizard.data['name_format'] == value)
                                                 for label, value in [('Case Number', 'number'), ('Username', 'username')]])
                self.padding = ui.TextInput(default=str(wizard.data['padding']), max_length=2)
                self.placeholder = ui.TextInput(default=wizard.data['placeholder'], required=False, max_length=150)
                self.mode = ui.Select(options=[discord.SelectOption(label=label, value=value, default=wizard.data['mode'] == value)
                                               for label, value in [('Automatic', 'auto'), ('Buttons', 'buttons'), ('Dropdown', 'dropdown')]])
                for label, component in [('Channel Name Format', self.format), ('Case Padding', self.padding),
                                         ('Dropdown Placeholder', self.placeholder), ('Mode', self.mode)]:
                    self.add_item(ui.Label(text=label, component=component))

            async def on_submit(self, i):
                if not await wizard.guard(i):
                    return
                try:
                    fmt, mode = self.format.values[0], self.mode.values[0]
                    width = int(self.padding.value)
                    if fmt not in ('number', 'username') or mode not in ('auto', 'buttons', 'dropdown') or not 0 <= width <= 10 or (mode == 'buttons' and len(wizard.data['categories']) > 5):
                        raise ValueError
                except (ValueError, IndexError):
                    return await i.response.send_message('Choose padding 0–10 and at most five categories for button mode.', ephemeral=True)
                wizard.data.update(name_format=fmt, padding=width, placeholder=self.placeholder.value.strip() or 'Choose a ticket category', mode=mode)
                wizard.render()
                await wizard.update_modal(i)
        await interaction.response.send_modal(DisplayModal())

    async def messages(self, interaction):
        if not await self.guard(interaction):
            return
        async def submit(i, values):
            if not await self.guard(i):
                return
            message = values[0].strip()
            if not message:
                return await i.response.send_message('Enter a welcome message.', ephemeral=True)
            self.data['welcome_message'] = message
            self.render()
            await self.update_modal(i)
        await interaction.response.send_modal(TextModal('Panel Messages',
            [('Welcome message ({user}, {category})', self.data['welcome_message'], True, True, None, 3000)], submit))

    async def roles(self, interaction):
        if not await self.guard(interaction):
            return
        async def submit(i, values):
            if not await self.guard(i):
                return
            try:
                ids = parse_ids(values[0])
            except ValueError as exc:
                return await i.response.send_message(str(exc), ephemeral=True)
            roles = await resolve_roles(i.guild, ids)
            if any(not roles[role_id] or roles[role_id].is_default() for role_id in ids):
                return await i.response.send_message('Choose existing support roles other than @everyone.', ephemeral=True)
            self.data['roles'] = ids
            self.render()
            await self.update_modal(i)
        await interaction.response.send_modal(TextModal('Support Roles', [('Role IDs, separated by commas', ', '.join(map(str, self.data['roles'])), True, False, None, 500)], submit))

    async def categories(self, interaction):
        if not await self.guard(interaction):
            return
        async def submit(i, values):
            if not await self.guard(i):
                return
            lines = [line.strip() for line in values[0].splitlines() if line.strip()]
            categories = []
            if len(lines) > 25:
                return await i.response.send_message('Choose at most 25 categories.', ephemeral=True)
            for line in lines:
                parts = line.split('|', 1)
                name, emoji = parts[0].strip(), parts[1].strip() if len(parts) > 1 else ''
                if not name or len(name) > 80 or len(emoji) > 200:
                    return await i.response.send_message('Use one category name per line, optionally followed by `| emoji`.', ephemeral=True)
                categories.append({'name': name, 'emoji': emoji})
            self.data['categories'] = categories
            self.render()
            await self.update_modal(i)
        current = '\n'.join(item['name'] + (' | ' + item['emoji'] if item['emoji'] else '') for item in self.data['categories'])
        await interaction.response.send_modal(TextModal('Ticket Categories', [('One name per line; optional | emoji', current, True, False, None, 2000)], submit))

    async def save(self, interaction):
        if not await self.guard(interaction):
            return
        self.busy = True
        try:
            problem = await self.cog.validate_panel(interaction.guild, self.data)
            if problem:
                return await interaction.response.send_message(problem, ephemeral=True)
            if self.panel_id:
                async with self.cog.panel_lock(self.panel_id):
                    row = await db.fetchone('SELECT 1 FROM ticket_panels WHERE id=? AND guild_id=? AND deleted=0', self.panel_id, self.guild_id)
                    if not row:
                        return await interaction.response.send_message('This panel no longer exists.', ephemeral=True)
                    await db.execute('UPDATE ticket_panels SET data=? WHERE id=? AND guild_id=?', json.dumps(self.data), self.panel_id, self.guild_id)
            else:
                self.panel_id = await db.insert('INSERT INTO ticket_panels (guild_id,data) VALUES (?,?)', self.guild_id, json.dumps(self.data))
            self.stop()
            display_id = await self.cog.display_panel_id(self.guild_id, self.panel_id, self.data)
            await interaction.response.edit_message(view=box(ui.TextDisplay(f'Panel **{display_id}** saved. Use `ticketpanel send {display_id}` to publish it.')))
        finally:
            self.busy = False

    async def cancel(self, interaction):
        if not await self.guard(interaction):
            return
        self.stop()
        await interaction.response.edit_message(view=box(ui.TextDisplay('Ticket panel setup cancelled.')))


class TicketPanels(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.ticket_locks = weakref.WeakValueDictionary()
        self.panel_locks = weakref.WeakValueDictionary()
        self.conn = None
        self.db_lock = asyncio.Lock()
        self.known_channels = set()
        self.active_channels = set()
        self.recovery_ready = False
        self.gateway_disconnected = False
        self.recovery_lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS ticket_panels (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, data TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS ticket_panel_settings (guild_id INTEGER PRIMARY KEY, no_response INTEGER NOT NULL DEFAULT 15, inactivity INTEGER NOT NULL DEFAULT 120, counter INTEGER NOT NULL DEFAULT 0, log_channel INTEGER);
        CREATE TABLE IF NOT EXISTS ticket_panel_tickets (channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL,
            owner_id INTEGER NOT NULL, panel_id INTEGER NOT NULL, number INTEGER NOT NULL, category_name TEXT NOT NULL,
            support_roles TEXT NOT NULL, transcript_id INTEGER, opened INTEGER NOT NULL, last_activity INTEGER NOT NULL,
            creator_sent INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0, retry_after INTEGER NOT NULL DEFAULT 0,
            activity_known INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS ticket_pending_deletions (channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, due INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS ticket_panel_events (channel_id INTEGER NOT NULL, guild_id INTEGER NOT NULL, number INTEGER NOT NULL,
            owner_id INTEGER NOT NULL, support_roles TEXT NOT NULL, action TEXT NOT NULL, actor_id INTEGER NOT NULL, created INTEGER NOT NULL);
        ''')
        async with db.conn.execute('PRAGMA table_info(ticket_panel_tickets)') as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        if 'activity_known' not in columns:
            await db.conn.execute('ALTER TABLE ticket_panel_tickets ADD COLUMN activity_known INTEGER NOT NULL DEFAULT 1')
        if 'archived' not in columns:
            await db.conn.execute('ALTER TABLE ticket_panel_tickets ADD COLUMN archived INTEGER NOT NULL DEFAULT 0')
        async with db.conn.execute('PRAGMA table_info(ticket_panel_settings)') as cursor:
            settings_columns = {row[1] for row in await cursor.fetchall()}
        if 'log_channel' not in settings_columns:
            await db.conn.execute('ALTER TABLE ticket_panel_settings ADD COLUMN log_channel INTEGER')
        async with db.conn.execute('PRAGMA table_info(ticket_pending_deletions)') as cursor:
            pending_columns = {row[1] for row in await cursor.fetchall()}
        if 'attempts' not in pending_columns:
            await db.conn.execute('ALTER TABLE ticket_pending_deletions ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0')
        if 'last_error' not in pending_columns:
            await db.conn.execute('ALTER TABLE ticket_pending_deletions ADD COLUMN last_error TEXT')
        if 'confirmed' not in pending_columns:
            await db.conn.execute('ALTER TABLE ticket_pending_deletions ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0')
        await db.conn.commit()
        self.conn = await db.open_connection()
        await self.refresh_ticket_cache()
        self.timeout_loop.start()

    async def refresh_ticket_cache(self):
        rows = await db.fetchall('SELECT channel_id,closed FROM ticket_panel_tickets')
        self.known_channels = {channel_id for channel_id, _ in rows}
        self.active_channels = {channel_id for channel_id, closed in rows if not closed}

    async def cog_unload(self):
        task = self.timeout_loop.get_task()
        self.timeout_loop.cancel()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self.conn:
            await self.conn.close()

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

    def lock_for(self, channel_id):
        return self.ticket_locks.setdefault(channel_id, asyncio.Lock())

    def panel_lock(self, panel_id):
        return self.panel_locks.setdefault(panel_id, asyncio.Lock())

    async def panel(self, guild_id, panel_id):
        row = await db.fetchone('SELECT data FROM ticket_panels WHERE id=? AND guild_id=? AND deleted=0', panel_id, guild_id)
        return json.loads(row[0]) if row else None

    async def ticket_panel_config(self, row):
        panel = await db.fetchone('SELECT data FROM ticket_panels WHERE id=? AND guild_id=?', row[2], row[0])
        return json.loads(panel[0]) if panel else {}

    async def resolve_panel(self, guild_id, panel_id):
        """Accept the unsigned display of imported panels without changing their stored IDs."""
        if not -(2**63) <= panel_id <= 2**63 - 1:
            return None
        data = await self.panel(guild_id, panel_id)
        if data is not None:
            return panel_id, data
        if panel_id > 0:
            data = await self.panel(guild_id, -panel_id)
            if data is not None and type(data.get('legacy_index')) is int:
                return -panel_id, data
            if panel_id <= 10000:
                stored_id = legacy_panel_id(guild_id, panel_id - 1)
                data = await self.panel(guild_id, stored_id)
                if data is not None and data.get('legacy_index') == panel_id - 1:
                    return stored_id, data
        return None

    async def display_panel_id(self, guild_id, panel_id, data):
        if -(2**63) < panel_id < 0 and type(data.get('legacy_index')) is int and await self.panel(guild_id, -panel_id) is None:
            return -panel_id
        return panel_id

    async def ticket(self, channel_id):
        return await db.fetchone('SELECT guild_id,owner_id,panel_id,number,category_name,support_roles,transcript_id,opened,last_activity,creator_sent,closed,retry_after,activity_known FROM ticket_panel_tickets WHERE channel_id=?', channel_id)

    async def is_advanced(self, channel_id):
        return bool(await db.fetchone('SELECT 1 FROM ticket_panel_tickets WHERE channel_id=?', channel_id))

    async def destination(self, row):
        panel = await self.panel(row[0], row[2])
        if panel and panel['transcript']:
            return panel['transcript']
        if row[6]:
            return row[6]
        setting = await db.fetchone('SELECT log_channel FROM ticket_panel_settings WHERE guild_id=?', row[0])
        if setting and setting[0]:
            return setting[0]
        legacy = await db.fetchone('SELECT log_channel FROM ticket_config WHERE guild_id=?', row[0])
        return legacy[0] if legacy else None

    async def validate_panel(self, guild, data):
        if not guild.me or not guild.me.guild_permissions.manage_channels or not guild.me.guild_permissions.manage_roles:
            return 'I need Manage Channels and Manage Roles to create private tickets.'
        if data['parent'] and not isinstance(await resolve_channel(guild, data['parent']), discord.CategoryChannel):
            return 'The ticket category no longer exists.'
        if data.get('closed_parent') and not isinstance(await resolve_channel(guild, data['closed_parent']), discord.CategoryChannel):
            return 'The closed ticket category no longer exists.'
        if data.get('mode') == 'buttons' and len(data['categories']) > 5:
            return 'Button mode supports at most five ticket categories.'
        for key in ('transcript', 'panel_channel'):
            if data[key]:
                channel = await resolve_channel(guild, data[key])
                if not isinstance(channel, discord.TextChannel):
                    return 'A selected text channel no longer exists.'
                perms = channel.permissions_for(guild.me)
                if not perms.view_channel or not perms.send_messages or (key == 'transcript' and not perms.attach_files):
                    return 'I cannot send to a selected channel or attach transcripts there.'
        roles = await resolve_roles(guild, data['roles'])
        if any(not roles[role_id] or roles[role_id].is_default() for role_id in data['roles']):
            return 'Choose existing support roles other than @everyone.'
        return None

    def panel_view(self, panel_id, data):
        action = ui.ActionRow()
        categories = data['categories']
        version = category_version(data)
        if categories and (data.get('mode') == 'dropdown' or (data.get('mode', 'auto') == 'auto' and len(categories) > 5)):
            options = [discord.SelectOption(label=item['name'], value=str(index), emoji=item['emoji'] or None)
                       for index, item in enumerate(categories)]
            action.add_item(ui.Select(custom_id=f'tp:select:{panel_id}:{version}', placeholder=data.get('placeholder') or 'Choose a ticket category', options=options))
        elif categories:
            for index, item in enumerate(categories):
                action.add_item(ui.Button(label=item['name'], emoji=item['emoji'] or None,
                                          style=STYLES[data['style']], custom_id=f'tp:open:{panel_id}:{index}:{version}'))
        else:
            action.add_item(ui.Button(label=data['label'] or None, emoji=data['emoji'] or None,
                                      style=STYLES[data['style']], custom_id=f'tp:open:{panel_id}:0'))
        view = neutral_box(ui.TextDisplay(f'### {data["name"]}\n{data["description"]}'))
        view.add_item(action)
        return view

    def control_row(self, closed=False, claims=True):
        row = ui.ActionRow()
        if closed:
            row.add_item(ui.Button(label='Reopen', style=discord.ButtonStyle.success, custom_id='tp:reopen'))
            row.add_item(ui.Button(label='Delete', style=discord.ButtonStyle.danger, custom_id='tp:delete'))
        else:
            row.add_item(ui.Button(label='Close', style=discord.ButtonStyle.danger, custom_id='tp:close'))
            if claims:
                row.add_item(ui.Button(label='Claim', style=discord.ButtonStyle.success, custom_id='tkt:claim'))
        if closed:
            row.add_item(ui.Button(label='Transcript', style=discord.ButtonStyle.secondary, custom_id='tp:transcript'))
        return row

    def controls(self, closed=False, claims=True):
        return box(ui.TextDisplay('Ticket controls'), self.control_row(closed, claims))

    async def claims_enabled(self, channel_id):
        row = await self.ticket(channel_id)
        if not row:
            return True
        data = await self.ticket_panel_config(row)
        return not data or data.get('claims', True)

    async def open_tickets(self, guild, owner_id, exclude=None):
        return await open_ticket_channels(guild, owner_id, exclude=exclude)

    async def log_event(self, channel, row, action, actor):
        try:
            now = int(time.time())
            await db.execute('INSERT INTO ticket_panel_events VALUES (?,?,?,?,?,?,?,?)',
                             channel.id, row[0], row[3], row[1], row[5], action, actor.id, now)
            destination = await self.destination(row)
            target = channel.guild.get_channel(destination) if destination else None
            if not target or target.id == channel.id:
                return
            view = ui.LayoutView(timeout=None)
            view.add_item(ui.Container(ui.TextDisplay(f'### Ticket #{row[3]:04d} · {action}\n<@{row[1]}> `{row[1]}` · by <@{actor.id}>\n<t:{now}:R>')))
            view.add_item(ui.ActionRow(ui.Button(label='Go to ticket', url=f'https://discord.com/channels/{row[0]}/{channel.id}')))
            view.add_item(ui.ActionRow(ui.Button(label='History', custom_id=f'tp:history:{channel.id}', style=discord.ButtonStyle.secondary)))
            await target.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            logging.exception('Could not record ticket event')

    @commands.group(name='ticketpanel', aliases=['tp'], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def ticketpanel(self, ctx):
        """Manage additional ticket panels."""
        await self.show_panels(ctx)

    async def show_panels(self, ctx):
        rows = await db.fetchall('SELECT id,data FROM ticket_panels WHERE guild_id=? AND deleted=0 ORDER BY id', ctx.guild.id)
        ids = {panel_id for panel_id, _ in rows}
        names = []
        for panel_id, raw in rows:
            data = json.loads(raw)
            display_id = -panel_id if -(2**63) < panel_id < 0 and type(data.get('legacy_index')) is int and -panel_id not in ids else panel_id
            names.append(f'`{display_id}` **{discord.utils.escape_markdown(data["name"])}**')
        settings = await self.settings(ctx.guild.id)
        text = ('### Ticket Panels\n' + ('\n'.join(names)[:2800] or 'No panels configured.') +
                f'\n**No response:** {settings[0]} minutes · **Inactivity:** {settings[1]} minutes\n'
                '-# Use setup, manage, send, delete or timeout.')
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @ticketpanel.command(name='list')
    @commands.has_guild_permissions(administrator=True)
    async def list_panels(self, ctx):
        await self.show_panels(ctx)

    @ticketpanel.command(name='setup', aliases=['create'])
    @commands.has_guild_permissions(administrator=True)
    async def setup_panel(self, ctx):
        wizard = PanelWizard(self, ctx)
        wizard.message = await ctx.send(view=wizard)

    @ticketpanel.command(name='manage', aliases=['edit'])
    @commands.has_guild_permissions(administrator=True)
    async def manage(self, ctx, panel_id: int):
        result = await self.resolve_panel(ctx.guild.id, panel_id)
        if result is None:
            return await ctx.send(view=error('Panel not found.'))
        panel_id, data = result
        wizard = PanelWizard(self, ctx, data, panel_id)
        wizard.message = await ctx.send(view=wizard)

    @ticketpanel.command(name='send')
    @commands.has_guild_permissions(administrator=True)
    async def send_panel(self, ctx, panel_id: int, channel: discord.TextChannel = None):
        result = await self.resolve_panel(ctx.guild.id, panel_id)
        if result is None:
            return await ctx.send(view=error('Panel not found.'))
        panel_id, data = result
        problem = await self.validate_panel(ctx.guild, data)
        if problem:
            return await ctx.send(view=error(problem))
        channel = channel or await resolve_channel(ctx.guild, data['panel_channel']) or ctx.channel
        permissions = channel.permissions_for(ctx.guild.me)
        if not permissions.view_channel or not permissions.send_messages:
            return await ctx.send(view=error('I need access to send in that channel.'))
        try:
            view = self.panel_view(panel_id, data)
            await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        except (discord.HTTPException, ValueError, TypeError):
            return await ctx.send(view=error('Could not send the panel. Check its emoji and channel permissions.'))
        if channel.id != ctx.channel.id:
            await ctx.send(view=success(f'Panel sent to {channel.mention}.'), allowed_mentions=discord.AllowedMentions.none())

    @ticketpanel.command(name='delete')
    @commands.has_guild_permissions(administrator=True)
    async def delete_panel(self, ctx, panel_id: int):
        result = await self.resolve_panel(ctx.guild.id, panel_id)
        if result is None:
            return await ctx.send(view=error('Panel not found.'))
        panel_id, data = result
        display_id = await self.display_panel_id(ctx.guild.id, panel_id, data)
        started = False
        async def confirm(interaction):
            nonlocal started
            if started or not interaction.user.guild_permissions.administrator:
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            started = True
            async with self.panel_lock(panel_id):
                await db.execute('UPDATE ticket_panels SET deleted=1 WHERE id=? AND guild_id=?', panel_id, ctx.guild.id)
            await interaction.response.edit_message(embed=None, view=box(ui.TextDisplay('Panel deleted. Existing tickets retain their settings.')))
        await send_confirm(ctx, f'Delete ticket panel {display_id}? Existing tickets will remain.', 'Delete Panel', confirm,
                           cancel_text='Panel deletion cancelled.')

    async def settings(self, guild_id):
        row = await db.fetchone('SELECT no_response,inactivity FROM ticket_panel_settings WHERE guild_id=?', guild_id)
        return row or (15, 120)

    @ticketpanel.command(name='timeout')
    @commands.has_guild_permissions(administrator=True)
    async def timeout(self, ctx, no_response: int, inactivity: int = 120):
        if not 1 <= no_response <= 10080 or not 1 <= inactivity <= 10080:
            return await ctx.send(view=error('Choose timeouts between 1 and 10,080 minutes.'))
        await db.execute('INSERT INTO ticket_panel_settings (guild_id,no_response,inactivity) VALUES (?,?,?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET no_response=excluded.no_response,inactivity=excluded.inactivity',
                         ctx.guild.id, no_response, inactivity)
        await ctx.send(view=success('Advanced ticket timeouts updated.'))

    async def next_number(self, guild_id):
        return await next_ticket_number(self.bot, guild_id)

    async def open_ticket(self, interaction, panel_id, category_index, expected_version=None):
        guild = interaction.guild
        data = await self.panel(guild.id, panel_id)
        if not data:
            return await interaction.followup.send('This panel no longer exists.', ephemeral=True)
        if expected_version is not None and category_version(data) != expected_version:
            return await interaction.followup.send('This panel changed. Ask an administrator to send it again.', ephemeral=True)
        categories = data['categories']
        if category_index < 0 or (categories and category_index >= len(categories)) or (not categories and category_index != 0):
            return await interaction.followup.send('That category no longer exists.', ephemeral=True)
        category = categories[category_index]['name'] if categories else data['name']
        problem = await self.validate_panel(guild, data)
        if problem:
            return await interaction.followup.send(problem, ephemeral=True)
        async with ticket_open_lock(self.bot, guild.id, interaction.user.id):
            async with self.panel_lock(panel_id):
                if await self.panel(guild.id, panel_id) != data:
                    return await interaction.followup.send('This panel changed. Please open it again.', ephemeral=True)
                existing = await self.open_tickets(guild, interaction.user.id)
                if len(existing) >= data.get('max_open', 1):
                    return await interaction.followup.send(f'You already have an open ticket: <#{existing[0]}> (ticket limit reached).', ephemeral=True)
                roles = await resolve_roles(guild, data['roles'])
                parent = await resolve_channel(guild, data['parent'])
                if data['parent'] and not isinstance(parent, discord.CategoryChannel):
                    return await interaction.followup.send('The ticket category is unavailable.', ephemeral=True)
                if any(not roles[role_id] or roles[role_id].is_default() for role_id in data['roles']):
                    return await interaction.followup.send('A support role is unavailable.', ephemeral=True)
                number = await self.next_number(guild.id)
                overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                              guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
                              interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True)}
                for role_id in data['roles']:
                    role = roles[role_id]
                    if role:
                        overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
                try:
                    channel = await guild.create_text_channel(channel_name(data, number, interaction.user), category=parent, overwrites=overwrites,
                                                              topic=f'Ticket of {interaction.user} ({interaction.user.id}) · {category}')
                except discord.HTTPException:
                    return await interaction.followup.send('Could not create the ticket channel.', ephemeral=True)
                now = int(time.time())
                try:
                    async with self.transaction():
                        await self.conn.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number,category_id) VALUES (?,?,?,?,NULL)',
                                                (channel.id, guild.id, interaction.user.id, number))
                        await self.conn.execute('INSERT INTO ticket_panel_tickets (channel_id,guild_id,owner_id,panel_id,number,category_name,support_roles,transcript_id,opened,last_activity) VALUES (?,?,?,?,?,?,?,?,?,?)',
                                                (channel.id, guild.id, interaction.user.id, panel_id, number, category, json.dumps(data['roles']), data['transcript'], now, now))
                    self.known_channels.add(channel.id)
                    self.active_channels.add(channel.id)
                    no_response, _ = await self.settings(guild.id)
                    welcome = data.get('welcome_message', initial_panel()['welcome_message']).replace('{user}', interaction.user.mention).replace('{category}', discord.utils.escape_markdown(category))
                    text = (f'### {discord.utils.escape_markdown(category)}\n{welcome}\n'
                            f'-# Please reply within {no_response} minutes to keep this ticket open.')
                    controls_message = await channel.send(view=box(ui.TextDisplay(text),
                                                self.control_row(claims=data.get('claims', True))),
                                       allowed_mentions=discord.AllowedMentions(users=[interaction.user], roles=False, everyone=False))
                    if data.get('auto_pin', False):
                        try:
                            await controls_message.pin(reason='Ticket controls')
                        except discord.HTTPException:
                            logging.warning('Could not pin controls for ticket %s', channel.id)
                except Exception:
                    self.known_channels.discard(channel.id)
                    self.active_channels.discard(channel.id)
                    try:
                        async with self.transaction():
                            await self.conn.execute('DELETE FROM ticket_panel_tickets WHERE channel_id=?', (channel.id,))
                            await self.conn.execute('DELETE FROM tickets WHERE channel_id=?', (channel.id,))
                    finally:
                        try:
                            await channel.delete(reason='Ticket setup failed')
                        except discord.HTTPException:
                            pass
                    raise
                await self.log_event(channel, await self.ticket(channel.id), 'Opened', interaction.user)
                await interaction.followup.send(f'Your ticket has been created: {channel.mention}', ephemeral=True)

    async def transcript(self, channel, *, refresh=False):
        """Archive a closed ticket. Call with the ticket lock held."""
        row = await self.ticket(channel.id)
        if not row or not row[10]:
            raise ValueError('Close the ticket before creating a transcript.')
        if not refresh and await db.fetchone('SELECT 1 FROM ticket_panel_tickets WHERE channel_id=? AND archived=1', channel.id):
            return False
        destination = await self.destination(row)
        if not destination or destination == channel.id:
            raise ValueError('Configure a separate transcript channel first.')
        target = await resolve_channel(channel.guild, destination)
        if not target or not hasattr(target, 'send'):
            raise ValueError('The transcript channel is unavailable.')
        title = f'{channel.guild.name} · ticket-{row[3]:04d}'
        filename = f'transcript-{channel.id}.html'
        view = box(ui.TextDisplay(f'### Ticket Transcript\nTicket **#{row[3]:04d}** · {discord.utils.escape_markdown(row[4])}'))
        view.add_item(ui.File(media=f'attachment://{filename}'))
        with await transcript.build(channel, title, f'Category: {row[4]} · Owner ID: {row[1]}') as data:
            attachment = discord.File(data, filename=filename)
            try:
                await target.send(view=view, file=attachment, allowed_mentions=discord.AllowedMentions.none())
            finally:
                attachment.close()

        await db.execute('UPDATE ticket_panel_tickets SET archived=1 WHERE channel_id=?', channel.id)
        return True

    async def retry_transcript(self, channel):
        async with self.lock_for(channel.id):
            return await self.transcript(channel)

    async def close(self, channel, by, automatic=False):
        async with self.lock_for(channel.id):
            return await self._close(channel, by, automatic=automatic)

    async def _close(self, channel, by, automatic=False):
        row = await self.ticket(channel.id)
        if not row or row[0] != channel.guild.id:
            raise TicketCloseError('This is not a recognized ticket.')
        if row[10]:
            raise TicketCloseError('This ticket is already closed.')
        if automatic:
            no_response, inactivity = await self.settings(row[0])
            if self.gateway_disconnected or not self.inactivity_reason(row, int(time.time()), no_response, inactivity):
                return False
        owner, previous = owner_overwrite(channel, row[1])
        overwrite = discord.PermissionOverwrite.from_pair(*previous.pair())
        overwrite.view_channel = False
        overwrite.send_messages = False
        await set_owner_overwrite(channel, row[1], owner, overwrite, reason='Ticket closed')
        try:
            if automatic:
                current = await self.ticket(channel.id)
                if (self.gateway_disconnected or not current or current[8] != row[8] or
                        not self.inactivity_reason(current, int(time.time()), no_response, inactivity)):
                    await set_owner_overwrite(channel, row[1], owner, previous if not previous.is_empty() else None,
                                              reason='Ticket activity resumed')
                    return False
            async with self.transaction():
                await self.conn.execute('UPDATE ticket_panel_tickets SET closed=1 WHERE channel_id=?', (channel.id,))
                await self.conn.execute('UPDATE tickets SET open=0 WHERE channel_id=?', (channel.id,))
        except Exception:
            try:
                await set_owner_overwrite(channel, row[1], owner, previous if not previous.is_empty() else None,
                                          reason='Ticket close failed')
            except Exception:
                logging.exception('Could not restore ticket permissions after close failure')
            raise
        self.active_channels.discard(channel.id)
        try:
            data = await self.ticket_panel_config(row)
            closed_parent = await resolve_channel(channel.guild, data.get('closed_parent'))
            options = {'category': closed_parent, 'sync_permissions': False} if isinstance(closed_parent, discord.CategoryChannel) else {}
            await channel.edit(name=f'closed-{row[3]:04d}', reason='Ticket closed', **options)
        except Exception:
            logging.exception('Ticket closed, but its channel could not be moved or renamed')
        try:
            await channel.send(view=self.controls(closed=True), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logging.exception('Ticket closed, but its controls could not be posted')
        await self.log_event(channel, row, 'Closed', by)
        try:
            await self.transcript(channel)
            return ClosedTicket.ARCHIVED
        except ValueError as exc:
            logging.warning('Ticket %s closed without a transcript: %s', channel.id, exc)
        except Exception:
            logging.exception('Ticket closed, but its transcript could not be posted')
        return ClosedTicket.RETAINED

    async def reopen(self, channel, by=None):
        row = await self.ticket(channel.id)
        if not row or not row[10]:
            raise ValueError('This ticket is not closed.')
        async with ticket_open_lock(self.bot, channel.guild.id, row[1]):
            async with self.lock_for(channel.id):
                row = await self.ticket(channel.id)
                if not row or not row[10]:
                    raise ValueError('This ticket is not closed.')
                if await db.fetchone('SELECT 1 FROM ticket_pending_deletions WHERE channel_id=? AND confirmed=1', channel.id):
                    raise ValueError('This ticket is pending deletion.')
                data = await self.ticket_panel_config(row)
                existing = await self.open_tickets(channel.guild, row[1], exclude=channel.id)
                if len(existing) >= data.get('max_open', 1):
                    raise ValueError('The member already has another open ticket.')
                owner = channel.guild.get_member(row[1])
                if owner is None:
                    try:
                        owner = await channel.guild.fetch_member(row[1])
                    except discord.NotFound as exc:
                        raise TicketCloseError('The ticket owner is no longer in this server.') from exc
                overwrite = channel.overwrites_for(owner)
                previous = discord.PermissionOverwrite.from_pair(*overwrite.pair())
                overwrite.view_channel = True
                overwrite.send_messages = True
                overwrite.read_message_history = True
                overwrite.attach_files = True
                await set_owner_overwrite(channel, row[1], owner, overwrite, reason='Ticket reopened')
                now = int(time.time())
                try:
                    async with self.transaction():
                        await self.conn.execute('UPDATE ticket_panel_tickets SET closed=0,archived=0,opened=?,last_activity=?,creator_sent=0,activity_known=1,retry_after=0 WHERE channel_id=?', (now, now, channel.id))
                        await self.conn.execute('UPDATE tickets SET open=1 WHERE channel_id=?', (channel.id,))
                except Exception:
                    try:
                        await set_owner_overwrite(channel, row[1], owner, previous if not previous.is_empty() else None,
                                                  reason='Ticket reopen failed')
                    except Exception:
                        logging.exception('Could not restore ticket permissions after reopen failure')
                    raise
                self.active_channels.add(channel.id)
                try:
                    parent = await resolve_channel(channel.guild, data.get('parent'))
                    options = {'category': parent, 'sync_permissions': False} if isinstance(parent, discord.CategoryChannel) else {}
                    await channel.edit(name=channel_name(data, row[3], owner), reason='Ticket reopened', **options)
                    await channel.send(view=self.controls(claims=data.get('claims', True)), allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    logging.exception('Ticket reopened, but its controls could not be posted')
                await self.log_event(channel, row, 'Reopened', by or channel.guild.me)

    async def delete_ticket(self, channel, by):
        async with self.lock_for(channel.id):
            row = await self.ticket(channel.id)
            if not row or not row[10]:
                raise ValueError('Close the ticket before deleting it.')
            if await db.fetchone('SELECT 1 FROM ticket_pending_deletions WHERE channel_id=? AND confirmed=1', channel.id):
                raise ValueError('This ticket is already pending deletion.')
            data = await self.ticket_panel_config(row)
            delay = data.get('delete_delay', 0)
            await self.transcript(channel)
            return await self._delete_closed(channel, by, row, delay)

    async def _delete_closed(self, channel, by, row, delay=0):
        if delay:
            await db.execute('INSERT INTO ticket_pending_deletions (channel_id,guild_id,due,confirmed) VALUES (?,?,?,1) '
                             'ON CONFLICT(channel_id) DO UPDATE SET due=excluded.due,confirmed=1,attempts=0,last_error=NULL',
                             channel.id, row[0], int(time.time()) + delay)
            return delay
        await channel.delete(reason=f'Ticket deleted by {by}')
        async with self.transaction():
            await self.conn.execute('DELETE FROM ticket_pending_deletions WHERE channel_id=?', (channel.id,))
            await self.conn.execute('DELETE FROM ticket_panel_tickets WHERE channel_id=?', (channel.id,))
            await self.conn.execute('DELETE FROM tickets WHERE channel_id=?', (channel.id,))
        self.active_channels.discard(channel.id)
        self.known_channels.discard(channel.id)
        return 0

    async def process_pending_deletions(self, now):
        rows = await db.fetchall('SELECT channel_id,guild_id FROM ticket_pending_deletions WHERE confirmed=1 AND due<=?', now)
        for channel_id, guild_id in rows:
            guild = self.bot.get_guild(guild_id)
            if not guild:
                await self.record_deletion_failure(channel_id, now, 'server unavailable')
                continue
            async with self.lock_for(channel_id):
                if not await db.fetchone('SELECT 1 FROM ticket_pending_deletions WHERE channel_id=? AND confirmed=1 AND due<=?', channel_id, now):
                    continue
                try:
                    channel = guild.get_channel(channel_id)
                    if not channel:
                        if not hasattr(guild, 'fetch_channel'):
                            raise ValueError('channel lookup unavailable')
                        try:
                            channel = await guild.fetch_channel(channel_id)
                        except discord.NotFound:
                            channel = None
                    if channel:
                        await self.transcript(channel, refresh=True)
                        await channel.delete(reason='Scheduled ticket deletion')
                    async with self.transaction():
                        await self.conn.execute('DELETE FROM ticket_pending_deletions WHERE channel_id=?', (channel_id,))
                        await self.conn.execute('DELETE FROM ticket_panel_tickets WHERE channel_id=?', (channel_id,))
                        await self.conn.execute('DELETE FROM tickets WHERE channel_id=?', (channel_id,))
                    self.known_channels.discard(channel_id)
                    self.active_channels.discard(channel_id)
                except Exception as exc:
                    logging.exception('Could not complete scheduled ticket deletion')
                    attempts = await self.record_deletion_failure(channel_id, now, type(exc).__name__)
                    channel = guild.get_channel(channel_id)
                    if attempts == MAX_DELETION_ATTEMPTS and channel:
                        try:
                            await channel.send('Scheduled deletion paused after repeated failures. Staff can fix the issue and use `ticket retrydelete`.',
                                               allowed_mentions=discord.AllowedMentions.none())
                        except discord.HTTPException:
                            logging.warning('Could not notify staff about paused deletion for ticket %s', channel_id)

    async def record_deletion_failure(self, channel_id, now, reason):
        async with db.transaction() as connection:
            await connection.execute('UPDATE ticket_pending_deletions SET attempts=attempts+1, last_error=?, '
                                     'due=CASE WHEN attempts+1>=? THEN ? ELSE ? END WHERE channel_id=?',
                                     (reason, MAX_DELETION_ATTEMPTS, PAUSED_DELETION_DUE, now + 900, channel_id))
            async with connection.execute('SELECT attempts FROM ticket_pending_deletions WHERE channel_id=?', (channel_id,)) as cursor:
                row = await cursor.fetchone()
        return row[0] if row else 0

    async def restore_closed_record(self, channel, owner, number, opened, *, panel_id=0, category='Support', roles='[]'):
        """Restore both ticket records together, without changing existing access or publishing anything."""
        guild_id = channel.guild.id
        async with self.lock_for(channel.id):
            async with self.transaction():
                async with self.conn.execute('SELECT guild_id,owner_id,number,closed FROM ticket_panel_tickets '
                                             'WHERE channel_id=?', (channel.id,)) as cursor:
                    advanced = await cursor.fetchone()
                if advanced is not None:
                    return advanced == (guild_id, owner, number, 1)
                async with self.conn.execute('SELECT guild_id,owner_id,number,open FROM tickets WHERE channel_id=?',
                                             (channel.id,)) as cursor:
                    basic = await cursor.fetchone()
                if basic is not None and basic != (guild_id, owner, number, 0):
                    return False
                await self.conn.execute(
                    'INSERT INTO ticket_panel_tickets (channel_id,guild_id,owner_id,panel_id,number,category_name,'
                    'support_roles,opened,last_activity,closed,activity_known) VALUES (?,?,?,?,?,?,?,?,?,1,0)',
                    (channel.id, guild_id, owner, panel_id, number, category, roles, opened, opened))
                await self.conn.execute(
                    'INSERT OR IGNORE INTO tickets (channel_id,guild_id,owner_id,number,open) VALUES (?,?,?,?,0)',
                    (channel.id, guild_id, owner, number))
                await self.conn.execute(
                    'INSERT INTO ticket_panel_settings (guild_id,counter) VALUES (?,?) '
                    'ON CONFLICT(guild_id) DO UPDATE SET counter=MAX(counter,excluded.counter)', (guild_id, number))
            self.known_channels.add(channel.id)
            self.active_channels.discard(channel.id)
        return True

    async def restore_closed_history(self, interaction):
        if not interaction.channel or interaction.channel.guild.id != interaction.guild_id:
            return False
        record = await db.fetchone(
            "SELECT owner_id,number,created,support_roles,action FROM ticket_panel_events WHERE channel_id=? "
            "AND guild_id=? AND action IN ('Opened','Closed','Reopened') ORDER BY rowid DESC LIMIT 1",
            interaction.channel_id, interaction.guild_id)
        if not record or record[4] != 'Closed':
            return False
        try:
            saved_roles = json.loads(record[3])
        except (TypeError, ValueError):
            return False
        if not isinstance(saved_roles, list) or any(type(role_id) is not int for role_id in saved_roles):
            return False
        role_ids = {role.id for role in interaction.user.roles}
        if not (await is_support(interaction.user, interaction.channel_id) or
                interaction.user.guild_permissions.manage_channels or role_ids.intersection(saved_roles)):
            return False
        owner, number, opened, roles, _ = record
        if not self.has_closed_ticket_access(interaction.channel, owner):
            return False
        return await self.restore_closed_record(interaction.channel, owner, number, opened, roles=roles)

    @staticmethod
    def has_closed_ticket_access(channel, owner_id):
        _, overwrite = owner_overwrite(channel, owner_id)
        return (channel.overwrites_for(channel.guild.default_role).view_channel is False and
                overwrite.view_channel is False and overwrite.send_messages is False)

    @staticmethod
    def closed_recovery_hint(channel, message):
        if (channel is None or message is None or getattr(message, 'webhook_id', None) is not None or
                getattr(getattr(message, 'channel', None), 'id', None) != channel.id or
                getattr(getattr(message, 'author', None), 'id', None) != getattr(channel.guild.me, 'id', None) or
                not getattr(channel.guild, 'me', None)):
            return None
        created = getattr(channel, 'created_at', None)
        hint = closed_ticket_topic(getattr(channel, 'topic', None), getattr(channel, 'name', ''),
                                   now=int(time.time()), created_at=int(created.timestamp()) if created else None)
        if not hint or hint[0] == channel.guild.me.id:
            return None
        return hint if TicketPanels.has_closed_ticket_access(channel, hint[0]) else None

    async def offer_closed_recovery(self, interaction):
        if not interaction.user.guild_permissions.manage_guild:
            return False
        channel, message = interaction.channel, getattr(interaction, 'message', None)
        hint = self.closed_recovery_hint(channel, message)
        if not hint:
            return False
        owner, number, _, _, _ = hint
        view = ui.View(timeout=60)
        recover = ui.Button(label='Recover Ticket', style=discord.ButtonStyle.primary)
        running = False

        async def confirm(i):
            nonlocal running
            if (running or i.user.id != interaction.user.id or i.guild_id != interaction.guild_id or
                    i.channel_id != interaction.channel_id or not i.user.guild_permissions.manage_guild):
                return await i.response.send_message('This recovery is unavailable.', ephemeral=True)
            running = True
            await i.response.defer(ephemeral=True, thinking=True)
            if not i.channel or i.channel.guild.id != i.guild_id or self.closed_recovery_hint(i.channel, message) != hint:
                return await i.followup.send('The channel metadata changed. Review the ticket again.', ephemeral=True)
            owner_id, num, opened, index, category = hint
            panel_id = legacy_panel_id(i.guild_id, index) if index is not None else 0
            restored = await self.restore_closed_record(i.channel, owner_id, num, opened, panel_id=panel_id, category=category)
            text = ('Closed ticket recovered. Use the original controls again.' if restored else
                    'The stored record conflicts with this recovery. No settings were changed.')
            await i.followup.send(text, ephemeral=True)
            view.stop()

        recover.callback = confirm
        view.add_item(recover)
        await interaction.response.send_message(
            f'The closed ticket record is missing. Verify that ticket **#{number}** belongs to <@{owner}> before recovering it. '
            'Recovery keeps the channel closed and does not send a transcript or delete anything.',
            view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return True

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        if interaction.type != discord.InteractionType.component or not interaction.guild:
            return
        custom_id = (interaction.data or {}).get('custom_id', '')
        if custom_id.startswith('ticket_create:'):
            parts = custom_id.split(':')
            try:
                if len(parts) != 4 or any(not part.isdigit() or len(part) > 20 for part in parts[1:3]):
                    raise ValueError('Invalid panel.')
                guild_id, legacy_index = int(parts[1]), int(parts[2])
                index = 0 if parts[3] == 'default' else int(parts[3])
                if guild_id != interaction.guild.id or legacy_index > 9999 or not 0 <= index <= 24:
                    raise ValueError('Invalid panel.')
                panel_id = legacy_panel_id(guild_id, legacy_index)
                data = await self.panel(guild_id, panel_id)
                if not data or data.get('legacy_index') != legacy_index:
                    raise ValueError('Invalid panel.')
            except (ValueError, TypeError, OverflowError):
                return await interaction.response.send_message('This panel is unavailable.', ephemeral=True)
            if data.get('categories'):
                # The old source encoded only an index. Verify the actual button
                # label before trusting that index after a panel has been edited.
                message = getattr(interaction, 'message', None)
                items = [item for row in getattr(message, 'components', ()) for item in getattr(row, 'children', ())]
                labels = [item['name'] for item in data['categories']]
                label = next((item.label for item in items if getattr(item, 'custom_id', None) == custom_id), None)
                if (parts[3] == 'default' or index >= len(labels) or not label or
                        labels[index] != label or labels.count(label) != 1):
                    return await interaction.response.send_message('This older panel must be sent again before opening a category.', ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                await self.open_ticket(interaction, panel_id, index, expected_version=category_version(data))
            except Exception:
                logging.exception('Could not open legacy ticket panel')
                await interaction.followup.send('Could not open the ticket.', ephemeral=True)
            return
        if not custom_id.startswith('tp:'):
            legacy = re.fullmatch(r'ticket_(close|confirm_close|reopen|delete|transcript):([0-9]{1,20})(?::([0-9]{1,20})(?::[0-9]{1,20})?)?', custom_id)
            if not legacy:
                return
            action, channel_id, _ = legacy.groups()
            if int(channel_id) != interaction.channel_id:
                return await interaction.response.send_message('This control belongs to another ticket.', ephemeral=True)
            custom_id = f'tp:{action}'
        else:
            legacy = None
        parts = custom_id.split(':')
        if len(parts) == 3 and parts[1] == 'history':
            try:
                channel_id = int(parts[2])
                if not 0 < channel_id <= 2**63 - 1:
                    raise ValueError
            except ValueError:
                return await interaction.response.send_message('Invalid ticket.', ephemeral=True)
            events = await db.fetchall('SELECT action,actor_id,created,support_roles FROM ticket_panel_events WHERE channel_id=? AND guild_id=? ORDER BY rowid DESC LIMIT 20', channel_id, interaction.guild.id)
            roles = {role.id for role in interaction.user.roles}
            if not events or not (interaction.user.guild_permissions.manage_guild or roles.intersection(json.loads(events[0][3]))):
                return await interaction.response.send_message('Ticket history is unavailable.', ephemeral=True)
            lines = [f'{action} · <@{actor}> · <t:{created}:R>' for action, actor, created, _ in reversed(events)]
            return await interaction.response.send_message(view=box(ui.TextDisplay('### Ticket history\n' + '\n'.join(lines))), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        if len(parts) >= 3 and parts[1] in ('open', 'select'):
            try:
                panel_id = int(parts[2])
                index = int(parts[3]) if parts[1] == 'open' else int(interaction.data['values'][0])
                version_index = 4 if parts[1] == 'open' else 3
                if len(parts) not in (version_index, version_index + 1):
                    raise ValueError
                version = parts[version_index] if len(parts) > version_index else None
            except (ValueError, IndexError, KeyError, TypeError):
                return await interaction.response.send_message('Invalid ticket panel.', ephemeral=True)
            data = await self.panel(interaction.guild.id, panel_id)
            if not data:
                return await interaction.response.send_message('This panel no longer exists.', ephemeral=True)
            if data.get('categories') and version is None:
                return await interaction.response.send_message('This older panel must be sent again before opening a category.', ephemeral=True)
            if version is not None and version != category_version(data):
                return await interaction.response.send_message('This panel changed. Ask an administrator to send it again.', ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                await self.open_ticket(interaction, panel_id, index, expected_version=version or category_version(data))
            except Exception:
                logging.exception('Could not open advanced ticket')
                await interaction.followup.send('Could not open the ticket.', ephemeral=True)
            return
        row = await self.ticket(interaction.channel_id)
        if not row and len(parts) == 2 and parts[1] in ('reopen', 'delete', 'transcript'):
            if await self.restore_closed_history(interaction):
                row = await self.ticket(interaction.channel_id)
            elif await self.offer_closed_recovery(interaction):
                return
        if not row or row[0] != interaction.guild_id:
            return await interaction.response.send_message(
                'This is not a recognized ticket. If the stored ticket is missing, ask a server manager to check its controls or restore its backup.',
                ephemeral=True)
        staff = await is_support(interaction.user, interaction.channel_id)
        if parts[1] == 'transcript':
            if not staff:
                return await interaction.response.send_message('Only support staff can archive closed tickets.', ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                sent = await self.retry_transcript(interaction.channel)
                text = 'Transcript posted in the transcript channel.' if sent else 'The transcript is already archived.'
            except ValueError as exc:
                text = str(exc)
            except (discord.HTTPException, OSError):
                logging.exception('Could not post ticket transcript')
                text = 'Could not post the transcript. Check the transcript channel and bot permissions.'
            await interaction.followup.send(text, ephemeral=True)
            return
        if parts[1] in ('close', 'confirm_close'):
            if interaction.user.id != row[1] and not staff:
                return await interaction.response.send_message('You cannot do that in this ticket.', ephemeral=True)
            if row[10]:
                return await interaction.response.send_message('This ticket is already closed.', ephemeral=True)
            if legacy and parts[1] == 'close':
                view = ui.View(timeout=60)
                confirm = ui.Button(label='Close', style=discord.ButtonStyle.danger)
                cancel = ui.Button(label='Cancel', style=discord.ButtonStyle.secondary)
                async def finish(i, *, closing):
                    if i.user.id != interaction.user.id or i.channel_id != interaction.channel_id or i.guild_id != interaction.guild_id:
                        return await i.response.send_message('This confirmation is unavailable.', ephemeral=True)
                    await i.response.edit_message(content='Closing this ticket...' if closing else 'Close cancelled.', view=None)
                    view.stop()
                    if closing:
                        fresh = await self.ticket(i.channel_id)
                        if not fresh or fresh[0] != i.guild_id or (i.user.id != fresh[1] and not await is_support(i.user, i.channel_id)):
                            return await i.followup.send('You cannot close this ticket.', ephemeral=True)
                        ok, outcome = await close_or_report(self.close, i.channel, i.user)
                        await i.edit_original_response(content=None, view=close_result_view(ok, outcome))
                async def yes(i):
                    await finish(i, closing=True)
                async def no(i):
                    await finish(i, closing=False)
                confirm.callback, cancel.callback = yes, no
                view.add_item(confirm).add_item(cancel)
                return await interaction.response.send_message('Close this ticket?', view=view, ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            ok, outcome = await close_or_report(self.close, interaction.channel, interaction.user)
            await interaction.followup.send(view=close_result_view(ok, outcome), ephemeral=True)
            return
        if parts[1] == 'reopen':
            if not staff:
                return await interaction.response.send_message('Only support staff can reopen tickets.', ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                await self.reopen(interaction.channel, interaction.user)
                await interaction.followup.send('Ticket reopened.', ephemeral=True)
            except Exception as exc:
                logging.exception('Could not reopen advanced ticket')
                text = str(exc) if isinstance(exc, ValueError) else 'Could not reopen the ticket.'
                await interaction.followup.send(text[:500], ephemeral=True)
            return
        if parts[1] == 'delete':
            if not staff:
                return await interaction.response.send_message('Only support staff can delete tickets.', ephemeral=True)
            if not row[10]:
                return await interaction.response.send_message('Close the ticket before deleting it.', ephemeral=True)
            view = ui.View(timeout=60)
            button = ui.Button(label='Confirm Delete', style=discord.ButtonStyle.danger)
            started = False
            async def confirm(i):
                nonlocal started
                if started or i.user.id != interaction.user.id or not await is_support(i.user, i.channel_id):
                    return await i.response.send_message('This action is unavailable.', ephemeral=True)
                started = True
                try:
                    await i.response.defer(ephemeral=True, thinking=True)
                    delay = await self.delete_ticket(i.channel, i.user)
                    text = f'Ticket archived; deletion scheduled in {delay} seconds.' if delay else 'Ticket archived and deleted.'
                    with suppress(discord.NotFound):
                        await i.followup.send(text, ephemeral=True)
                except ValueError as exc:
                    started = False
                    await i.followup.send(str(exc), ephemeral=True)
                except Exception:
                    started = False
                    logging.exception('Could not archive and delete advanced ticket')
                    await i.followup.send('Could not archive and delete the ticket.', ephemeral=True)
            button.callback = confirm
            view.add_item(button)
            await interaction.response.send_message('Delete this closed ticket? Its transcript must be saved in the configured transcript channel.', view=view, ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or message.author.bot or message.channel.id not in self.active_channels:
            return
        created = int(message.created_at.timestamp())
        await db.execute('UPDATE ticket_panel_tickets SET creator_sent=1,last_activity=MAX(last_activity,?),activity_known=1 '
                         'WHERE channel_id=? AND guild_id=? AND owner_id=? AND closed=0',
                         created, message.channel.id, message.guild.id, message.author.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if channel.id not in self.known_channels:
            return
        async with self.transaction():
            await self.conn.execute('DELETE FROM ticket_pending_deletions WHERE channel_id=?', (channel.id,))
            await self.conn.execute('DELETE FROM ticket_panel_tickets WHERE channel_id=?', (channel.id,))
            await self.conn.execute('DELETE FROM tickets WHERE channel_id=? AND guild_id=?', (channel.id, channel.guild.id))
        self.active_channels.discard(channel.id)
        self.known_channels.discard(channel.id)

    @staticmethod
    def inactivity_reason(row, now, no_response, inactivity):
        if not row or row[10] or not row[12]:
            return None
        if not row[9]:
            return 'No response from ticket creator' if now - row[7] >= no_response * 60 else None
        return 'Ticket creator inactive' if now - row[8] >= inactivity * 60 else None

    async def recover_one(self, channel_id, guild_id, owner_id, opened):
        await db.execute('UPDATE ticket_panel_tickets SET activity_known=0 WHERE channel_id=?', channel_id)
        guild = self.bot.get_guild(guild_id)
        channel = guild and guild.get_channel(channel_id)
        if not channel or not hasattr(channel, 'history'):
            await db.execute('UPDATE ticket_panel_tickets SET retry_after=? WHERE channel_id=?', int(time.time()) + 900, channel_id)
            return
        try:
            after = datetime.datetime.fromtimestamp(max(0, opened - 1), tz=datetime.timezone.utc)
            async for message in channel.history(limit=None, after=after, oldest_first=False):
                if message.author.id == owner_id:
                    await db.execute('UPDATE ticket_panel_tickets SET creator_sent=1,last_activity=MAX(last_activity,?) WHERE channel_id=?',
                                     int(message.created_at.timestamp()), channel_id)
                    break
        except Exception:
            logging.exception('Could not recover advanced ticket activity')
            await db.execute('UPDATE ticket_panel_tickets SET retry_after=? WHERE channel_id=?', int(time.time()) + 900, channel_id)
            return
        await db.execute('UPDATE ticket_panel_tickets SET activity_known=1,retry_after=0 WHERE channel_id=?', channel_id)

    async def recover_activity(self):
        async with self.recovery_lock:
            await db.execute('UPDATE ticket_panel_tickets SET activity_known=0 WHERE closed=0')
            rows = await db.fetchall('SELECT channel_id,guild_id,owner_id,opened FROM ticket_panel_tickets '
                                     'WHERE closed=0 AND retry_after<=?', int(time.time()))
            for channel_id, guild_id, owner_id, opened in rows:
                try:
                    async with self.lock_for(channel_id):
                        await self.recover_one(channel_id, guild_id, owner_id, opened)
                except Exception:
                    logging.exception('Could not reconcile activity for ticket %s', channel_id)
            self.recovery_ready = True

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.gateway_disconnected = True

    @commands.Cog.listener()
    async def on_resumed(self):
        self.gateway_disconnected = False

    @commands.Cog.listener()
    async def on_ready(self):
        # READY follows a fresh gateway session; RESUMED replays missed events.
        self.gateway_disconnected = True
        self.recovery_ready = False
        try:
            await self.recover_activity()
        except Exception:
            self.recovery_ready = False
            logging.exception('Could not reconcile tickets after gateway READY')
        finally:
            self.gateway_disconnected = False

    @tasks.loop(minutes=1)
    async def timeout_loop(self):
        if self.gateway_disconnected:
            return
        if not self.recovery_ready:
            try:
                await self.recover_activity()
            except Exception:
                logging.exception('Could not initialize advanced ticket recovery')
                return
        now = int(time.time())
        try:
            channels = await db.fetchall('SELECT channel_id,guild_id FROM ticket_panel_tickets WHERE closed=0 AND retry_after<=?', now)
        except Exception:
            logging.exception('Could not load inactive ticket candidates')
            return
        for channel_id, guild_id in channels:
            try:
                guild = self.bot.get_guild(guild_id)
                channel = guild and guild.get_channel(channel_id)
                if not channel:
                    continue
                async with self.lock_for(channel_id):
                    row = await self.ticket(channel_id)
                    if row and not row[12]:
                        await self.recover_one(channel_id, guild_id, row[1], row[7])
                        row = await self.ticket(channel_id)
                    no_response, inactivity = await self.settings(guild_id)
                    if not self.inactivity_reason(row, int(time.time()), no_response, inactivity):
                        continue
                    await self._close(channel, guild.me, automatic=True)
            except Exception:
                logging.exception('Could not close inactive advanced ticket %s', channel_id)
                try:
                    await db.execute('UPDATE ticket_panel_tickets SET retry_after=? WHERE channel_id=?',
                                     int(time.time()) + 900, channel_id)
                except Exception:
                    logging.exception('Could not schedule a retry for ticket %s', channel_id)
        try:
            await self.process_pending_deletions(now)
        except Exception:
            logging.exception('Could not process pending ticket deletions')

    @timeout_loop.before_loop
    async def before_timeout(self):
        await self.bot.wait_until_ready()
        try:
            await self.recover_activity()
        except Exception:
            logging.exception('Could not recover advanced ticket activity')


async def setup(bot):
    await bot.add_cog(TicketPanels(bot))
