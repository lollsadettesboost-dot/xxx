import asyncio
import io
import json
import logging
import re
import sqlite3
import time
from contextlib import suppress
from types import SimpleNamespace
from urllib.parse import urlsplit
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import sep, error, success, ACCENT
from utils.banners import banner
from utils.components import finish, button, row, panel, Owned, TextModal, confirm_view
from utils import transcript
from utils.ticketclose import ClosedTicket, TicketCloseError, close_or_report, close_result_view, owner_overwrite, set_owner_overwrite
from utils.ticketlocks import next_ticket_number, open_ticket_channels, ticket_open_lock

PLACEHOLDER = "— Ticket category buttons / select menu will appear here —"


def category_emoji_valid(emoji):
    if not emoji:
        return True
    if re.fullmatch(r'<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,20}>', emoji):
        return True
    return bool(re.fullmatch(r'(?:[0-9#*]\ufe0f?\u20e3|[\U0001f1e6-\U0001f1ff]{2}|'
                             r'[\u00a9\u00ae\u203c\u2049\u2122\u2139\u2190-\u21ff\u2300-\u23ff'
                             r'\u25aa-\u27bf\u2934\u2935\u2b00-\u2bff\u3030\u303d\u3297\u3299'
                             r'\U0001f000-\U0001faff][\ufe0f\u200d\U0001f000-\U0001faff'
                             r'\U000e0020-\U000e007f\u2600-\u27bf]*)', emoji))


def validate_panel_view(view):
    if sum(len(item.content) for item in view.walk_children() if isinstance(item, ui.TextDisplay)) > 4000:
        raise ValueError('The panel text exceeds 4,000 characters.')


def component_url(value):
    try:
        parts = urlsplit(value)
        return parts.scheme in ('http', 'https') and bool(parts.hostname) and not parts.username and not parts.password
    except ValueError:
        return False


def component_lines(kind, value):
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    limit = 10 if kind == 'gallery' else 5
    if not 1 <= len(lines) <= limit:
        raise ValueError(f'Enter between 1 and {limit} items.')
    if kind == 'gallery':
        if any(not component_url(url) for url in lines):
            raise ValueError('Enter one valid HTTP or HTTPS URL per line.')
        return {'type': 'gallery', 'urls': lines}
    items = []
    for line in lines:
        label, delimiter, url = line.partition('|')
        label, url = label.strip(), url.strip()
        if not delimiter or not label or len(label) > 80 or not component_url(url):
            raise ValueError('Use one valid Label | URL per line; labels must be at most 80 characters.')
        items.append((label, url))
    return {'type': 'links', 'items': items}


async def cfg(gid):
    r = await db.fetchone("SELECT panel_style, panel_data, panel_type, log_channel, parent_category, counter, panel_channel FROM ticket_config WHERE guild_id=?", gid)
    if not r:
        return None
    return {"style": r[0], "data": json.loads(r[1]), "type": r[2], "log": r[3], "parent": r[4], "counter": r[5], "panel_channel": r[6]}


def blocks_to_items(blocks, selector=None):
    """Container builder ke blocks -> V2 components (preview aur panelsend dono yahi use karte hain)."""
    out = []
    for b in blocks:
        t = b["type"]
        if t == "text":
            out.append(ui.TextDisplay(b["content"]))
        elif t == "thumb":
            out.append(ui.Section(ui.TextDisplay(b["content"]), accessory=ui.Thumbnail(media=b["url"])))
        elif t == "sep":
            spacing = discord.SeparatorSpacing.large if b.get('spacing') == 'large' else discord.SeparatorSpacing.small
            out.append(ui.Separator(visible=b.get('visible', True), spacing=spacing))
        elif t == "image":
            out.append(ui.MediaGallery(discord.MediaGalleryItem(media=b["url"])))
        elif t == "gallery":
            out.append(ui.MediaGallery(*[discord.MediaGalleryItem(media=u) for u in b["urls"][:10]]))
        elif t == "links":
            r = ui.ActionRow()
            for label, url in b["items"][:5]:
                r.add_item(ui.Button(label=label[:80], url=url, style=discord.ButtonStyle.link))
            out.append(r)
        elif t == "selector":
            out.append(selector if selector is not None else ui.TextDisplay(f"-# {PLACEHOLDER}"))
    return out


async def categories(gid):
    rows = await db.fetchall("SELECT id, name, emoji, questions FROM ticket_categories WHERE guild_id=? ORDER BY id", gid)
    return [{"id": r[0], "name": r[1], "emoji": r[2], "questions": json.loads(r[3] or "[]")} for r in rows]


async def ticket_row(channel_id, *, closed=False):
    r = await db.fetchone("SELECT guild_id, owner_id, number, category_id, claimed_by FROM tickets WHERE channel_id=? AND open=?", channel_id, int(not closed))
    return {"guild": r[0], "owner": r[1], "number": r[2], "category": r[3], "claimed": r[4]} if r else None


async def is_support(member: discord.Member, channel_id=None):
    if member.guild_permissions.manage_guild:
        return True
    ids = {r[0] for r in await db.fetchall("SELECT role_id FROM ticket_support WHERE guild_id=?", member.guild.id)}
    if channel_id:
        row_ = await db.fetchone("SELECT support_roles FROM ticket_panel_tickets WHERE channel_id=? AND guild_id=?", channel_id, member.guild.id)
        if row_:
            channel = member.guild.get_channel(channel_id)
            if member.guild_permissions.manage_channels or (channel and channel.permissions_for(member).manage_channels):
                return True
            ids.update(json.loads(row_[0] or "[]"))
    return any(r.id in ids for r in member.roles)


def opener_row(cats, kind):
    r = ui.ActionRow()
    if kind == "select":
        r.add_item(ui.Select(custom_id="tkt:select", placeholder="Select a ticket category...", options=[
            discord.SelectOption(label=c["name"], value=str(c["id"]), emoji=c["emoji"] or None) for c in cats[:25]]))
    else:
        for c in cats[:5]:
            r.add_item(ui.Button(label=c["name"], emoji=c["emoji"] or None, custom_id=f"tkt:open:{c['id']}", style=discord.ButtonStyle.secondary))
    return r


# ------------------------------------------------------------- setup session
class TicketSetup(Owned):
    def __init__(self, ctx, existing):
        super().__init__(ctx)
        ex = existing or {}
        self.style = ex.get("style")
        d = ex.get("data") or {}
        self.blocks = d.get("blocks") or [{"type": "text", "content": "## Support Tickets\nClick a button below to open a ticket."}, {"type": "selector"}]
        self.accent = d.get("accent")
        self.embed = d.get("embed") or {"title": "Support Tickets", "description": "Click a button below to open a ticket.", "color": "FFFFFF"}
        self.kind = ex.get("type") or "buttons"
        self.log = ex.get("log")
        self.parent = ex.get("parent")
        self.panel_channel = ex.get("panel_channel")
        self.support = None
        self.sel = 0
        self.message = None

    async def allowed(self, interaction):
        if (interaction.user.id != self.author_id or interaction.guild_id != self.ctx.guild.id or
                not interaction.user.guild_permissions.manage_guild):
            await interaction.response.send_message('This setup belongs to its server manager.', ephemeral=True)
            return False
        return True

    def guard(self, callback):
        async def checked(interaction):
            if await self.allowed(interaction):
                await callback(interaction)
        return checked

    def guard_modal(self, callback):
        async def checked(interaction, values):
            if await self.allowed(interaction):
                await callback(interaction, values)
        return checked

    async def update_modal(self, interaction, view):
        if interaction.message:
            await interaction.response.edit_message(view=view)
        elif self.message:
            await interaction.response.defer()
            await self.message.edit(view=view)
        else:
            await interaction.response.send_message('Setup expired. Run `ticket setup` again.', ephemeral=True)

    def start(self):
        async def go_container(i):
            self.style = "container"
            await i.response.edit_message(view=self.builder())

        async def go_embed(i):
            self.style = "embed"

            async def done(mi, vals):
                colour = vals[2].strip().lstrip('#') or 'FFFFFF'
                if len(colour) != 6 or any(c not in '0123456789abcdefABCDEF' for c in colour):
                    return await mi.response.send_message('Enter a six-digit hexadecimal colour.', ephemeral=True)
                self.embed = {"title": vals[0], "description": vals[1], "color": colour}
                await self.update_modal(mi, self.configure())
            e = self.embed
            await i.response.send_modal(TextModal("Ticket Panel Embed", [("Title", e.get("title"), False, False), ("Description", e.get("description"), True, True),
                                                                          ("Colour (hex)", e.get("color"), False, False)], self.guard_modal(done)))

        return panel(
            banner("ticket"), ui.TextDisplay("> Choose how your ticket panel will look in the support channel."), sep(),
            row(button("Container", self.guard(go_container)), button("Embed", self.guard(go_embed)),
                button("Cancel", self.guard(self.cancel))))

    def preview(self):
        return blocks_to_items(self.blocks)

    def builder(self):
        names = {"text": "Text Display", "thumb": "Section with Thumbnail", "sep": "Separator", "image": "Image", "gallery": "Media Gallery",
                 "links": "Link Buttons Row", "selector": "Ticket Selector — buttons/menu placeholder"}
        self.sel = min(self.sel, len(self.blocks) - 1)
        pick = ui.Select(placeholder="Select a component to manage...", options=[
            discord.SelectOption(label=f"{n + 1}. {names[b['type']]}"[:100], value=str(n), default=n == self.sel,
                                 description=(b.get("content") or b.get("url") or "")[:90] or None) for n, b in enumerate(self.blocks) if n // 25 == self.sel // 25])

        async def choose(i):
            self.sel = int(pick.values[0])
            await i.response.edit_message(view=self.builder())
        pick.callback = self.guard(choose)

        add = ui.Select(placeholder="Add a new component...", options=[
            discord.SelectOption(label="Text Display", value="text", description="A block of formatted text (markdown supported)."),
            discord.SelectOption(label="Section with Thumbnail", value="thumb", description="Text content with a thumbnail image accessory."),
            discord.SelectOption(label="Separator", value="sep", description="A spacer line, optionally with a divider."),
            discord.SelectOption(label="Media Gallery", value="gallery", description="Up to 10 image/video URLs in a gallery."),
            discord.SelectOption(label="Link Buttons Row", value="links", description="Up to 5 link buttons in a row.")])

        async def add_cb(i):
            k = add.values[0]
            if len(self.blocks) >= 25:
                return await i.response.send_message('Remove a block before adding another (maximum 25).', ephemeral=True)
            if k == "sep":
                self.blocks.append({"type": "sep"})
                self.sel = len(self.blocks) - 1
                return await i.response.edit_message(view=self.builder())

            async def done(mi, vals):
                if k == "text":
                    blk = {"type": "text", "content": vals[0]}
                elif k == "thumb":
                    blk = {"type": "thumb", "content": vals[0], "url": vals[1].strip()}
                elif k == "gallery":
                    try:
                        blk = component_lines(k, vals[0])
                    except ValueError as exc:
                        return await mi.response.send_message(str(exc), ephemeral=True)
                else:
                    try:
                        blk = component_lines(k, vals[0])
                    except ValueError as exc:
                        return await mi.response.send_message(str(exc), ephemeral=True)
                if k == "thumb" and not component_url(vals[1].strip()):
                    return await mi.response.send_message("Enter a valid thumbnail URL.", ephemeral=True)
                if len(self.blocks) >= 25:
                    return await mi.response.send_message('Remove a block before adding another (maximum 25).', ephemeral=True)
                self.blocks.append(blk)
                self.sel = len(self.blocks) - 1
                await self.update_modal(mi, self.builder())
            fields = {"text": [("Content (markdown supported)", None, True, True)],
                      "thumb": [("Text content", None, True, True), ("Thumbnail image URL", None, False, True)],
                      "gallery": [("Image/video URLs (one per line, max 10)", None, True, True)],
                      "links": [("Buttons — one per line: Label | URL (max 5)", None, True, True)]}[k]
            await i.response.send_modal(TextModal(f"Add {names[k]}"[:45], fields, self.guard_modal(done)))
        add.callback = self.guard(add_cb)

        async def edit(i):
            b = self.blocks[self.sel]
            async def done(mi, vals):
                if not any(block is b for block in self.blocks):
                    return await mi.response.send_message('This block no longer exists.', ephemeral=True)
                if b['type'] == 'selector':
                    kind = vals[0].strip().lower()
                    if kind not in ('buttons', 'select'):
                        return await mi.response.send_message('Choose buttons or select.', ephemeral=True)
                    self.kind = kind
                elif b['type'] == 'sep':
                    visible, spacing = (value.strip().lower() for value in vals)
                    if visible not in ('yes', 'no') or spacing not in ('small', 'large'):
                        return await mi.response.send_message('Choose yes or no and small or large.', ephemeral=True)
                    b.update(visible=visible == 'yes', spacing=spacing)
                elif b['type'] in ('gallery', 'links'):
                    try:
                        b.update(component_lines(b['type'], vals[0]))
                    except ValueError as exc:
                        return await mi.response.send_message(str(exc), ephemeral=True)
                elif b["type"] == "image":
                    if not component_url(vals[0].strip()):
                        return await mi.response.send_message('Enter a valid image URL.', ephemeral=True)
                    b["url"] = vals[0].strip()
                else:
                    if b['type'] == 'thumb' and not component_url(vals[1].strip()):
                        return await mi.response.send_message('Enter a valid thumbnail URL.', ephemeral=True)
                    b["content"] = vals[0]
                    if b["type"] == "thumb":
                        b["url"] = vals[1].strip()
                await self.update_modal(mi, self.builder())
            if b['type'] == 'selector':
                fields = [('Panel type: buttons or select', self.kind, False, True)]
            elif b['type'] == 'sep':
                fields = [('Visible divider: yes or no', 'yes' if b.get('visible', True) else 'no', False, True),
                          ('Spacing: small or large', b.get('spacing', 'small'), False, True)]
            elif b['type'] == 'gallery':
                fields = [('Image/video URLs (one per line)', '\n'.join(b['urls']), True, True)]
            elif b['type'] == 'links':
                fields = [('Buttons — one per line: Label | URL', '\n'.join(f'{label} | {url}' for label, url in b['items']), True, True)]
            else:
                fields = [("Image URL", b.get("url"), False, True)] if b["type"] == "image" else [("Content (markdown supported)", b["content"], True, True)] + \
                     ([("Thumbnail image URL", b.get("url"), False, True)] if b["type"] == "thumb" else [])
            await i.response.send_modal(TextModal("Edit Block", fields, self.guard_modal(done)))

        def mover(d):
            async def cb(i):
                j = self.sel + d
                if 0 <= j < len(self.blocks):
                    self.blocks[self.sel], self.blocks[j] = self.blocks[j], self.blocks[self.sel]
                    self.sel = j
                await i.response.edit_message(view=self.builder())
            return self.guard(cb)

        async def remove(i):
            if self.blocks[self.sel]["type"] == "selector":
                return await i.response.send_message("The ticket selector can't be removed.", ephemeral=True)
            self.blocks.pop(self.sel)
            await i.response.edit_message(view=self.builder())

        async def accent(i):
            async def done(mi, vals):
                value = vals[0].strip().lstrip('#')
                if value and (len(value) != 6 or any(c not in '0123456789abcdefABCDEF' for c in value)):
                    return await mi.response.send_message('Enter a six-digit hexadecimal colour.', ephemeral=True)
                self.accent = value or None
                await self.update_modal(mi, self.builder())
            await i.response.send_modal(TextModal("Accent Color", [("Hex colour (blank = none)", self.accent, False, False)], self.guard_modal(done)))

        async def nxt(i):
            await i.response.edit_message(view=self.configure())

        try:
            preview = self.preview()
            # Reserve room for the builder's own menus and buttons.
            trial = panel(*preview)
            if len(list(trial.walk_children())) > 20:
                raise ValueError('Preview needs a compact display.')
            if sum(len(item.content) for item in trial.walk_children() if isinstance(item, ui.TextDisplay)) > 3500:
                raise ValueError('Preview needs a compact display.')
        except (KeyError, TypeError, ValueError):
            preview = [ui.TextDisplay('Full preview exceeds the editor limit. Select a block to edit it.')]
        return panel(
            ui.TextDisplay(f"### Ticket Panel — Container Builder\nAccent Color: {('#' + self.accent) if self.accent else 'none'}\nPanel type: {self.kind}\nBlocks: {len(self.blocks)}"),
            sep(), *preview, sep(), row(pick),
            row(button("Edit", self.guard(edit)), button("Move Up", mover(-1)), button("Move Down", mover(1)),
                button("Remove", self.guard(remove), discord.ButtonStyle.danger)),
            row(add),
            row(button("Accent Color", self.guard(accent)), button("Next » Configure", self.guard(nxt), discord.ButtonStyle.success)))

    def configure(self):
        panel_ch = ui.ChannelSelect(placeholder="Panel channel...", channel_types=[discord.ChannelType.text],
                                    default_values=[discord.Object(id=self.panel_channel)] if self.panel_channel else [])
        parent = ui.ChannelSelect(placeholder="Ticket channel category...", channel_types=[discord.ChannelType.category],
                                  default_values=[discord.Object(id=self.parent)] if self.parent else [])
        role = ui.RoleSelect(placeholder="Support role (optional)...", default_values=[discord.Object(id=self.support)] if self.support else [])
        log = ui.ChannelSelect(placeholder="Log channel (optional)...", channel_types=[discord.ChannelType.text],
                               default_values=[discord.Object(id=self.log)] if self.log else [])
        kind = ui.Select(placeholder='Ticket opener style...', options=[
            discord.SelectOption(label='Buttons', value='buttons', default=self.kind == 'buttons'),
            discord.SelectOption(label='Select menu', value='select', default=self.kind == 'select')])

        def setter(attr, sel):
            async def cb(i):
                setattr(self, attr, sel.values[0].id)
                await i.response.edit_message(view=self.configure())
            return self.guard(cb)
        panel_ch.callback, parent.callback = setter("panel_channel", panel_ch), setter("parent", parent)
        role.callback, log.callback = setter("support", role), setter("log", log)

        async def set_kind(i):
            self.kind = kind.values[0]
            await i.response.edit_message(view=self.configure())
        kind.callback = self.guard(set_kind)

        async def back(i):
            await i.response.edit_message(view=self.builder() if self.style == "container" else self.start())
        txt = lambda v, k: (f"<#{v}>" if k == "c" else f"<@&{v}>") if v else "Not selected"
        return panel(
            ui.TextDisplay("## Ticket Setup — Configure"), sep(),
            ui.TextDisplay(f"Panel channel: {txt(self.panel_channel, 'c')}\nTicket category: {txt(self.parent, 'c')}\n"
                           f"Support role: {txt(self.support, 'r')}\nLog channel: {txt(self.log, 'c')}\nPanel type: {self.kind}"),
            row(panel_ch), row(parent), row(role), row(log), row(kind),
            row(button("Back", self.guard(back)), button("Save & Finish", self.guard(self.save), discord.ButtonStyle.success),
                button("Cancel", self.guard(self.cancel), discord.ButtonStyle.danger)))

    async def save(self, i):
        if not self.panel_channel:
            return await i.response.send_message("Select a panel channel first.", ephemeral=True)
        if self.style == 'container':
            try:
                validate_panel_view(panel(*blocks_to_items(self.blocks, opener_row(
                    [{'id': n, 'name': str(n), 'emoji': None} for n in range(5)], self.kind))))
            except ValueError:
                return await i.response.send_message('Reduce the panel text or component count before saving.', ephemeral=True)
        data = {"blocks": self.blocks, "accent": self.accent, "embed": self.embed}
        await db.execute("INSERT INTO ticket_config (guild_id, panel_style, panel_data, panel_type, log_channel, parent_category, counter, panel_channel) "
                         "VALUES (?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT(guild_id) DO UPDATE SET panel_style=excluded.panel_style, "
                         "panel_data=excluded.panel_data, panel_type=excluded.panel_type, log_channel=excluded.log_channel, "
                         "parent_category=excluded.parent_category, panel_channel=excluded.panel_channel",
                         i.guild_id, self.style, json.dumps(data), self.kind, self.log, self.parent, self.panel_channel)
        if self.support:
            await db.execute("INSERT OR IGNORE INTO ticket_support VALUES (?, ?)", i.guild_id, self.support)
        await i.response.edit_message(view=panel(ui.TextDisplay(
            "### Configuration Complete\nYou may use `ticket panelsend` command to send ticket panel to the channel.\n"
            "-# Run `category add` command to add categories to the ticket panel!")))

    async def cancel(self, i):
        await finish(i, "Setup cancelled.")


# ------------------------------------------------------------- cog
class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS ticket_config (guild_id INTEGER PRIMARY KEY, panel_style TEXT, panel_data TEXT, panel_type TEXT,
            log_channel INTEGER, parent_category INTEGER, counter INTEGER DEFAULT 0, panel_channel INTEGER);
        CREATE TABLE IF NOT EXISTS ticket_categories (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, name TEXT, emoji TEXT, questions TEXT);
        CREATE TABLE IF NOT EXISTS ticket_support (guild_id INTEGER, role_id INTEGER, PRIMARY KEY (guild_id, role_id));
        CREATE TABLE IF NOT EXISTS tickets (channel_id INTEGER PRIMARY KEY, guild_id INTEGER, owner_id INTEGER, number INTEGER,
            category_id INTEGER, claimed_by INTEGER, open INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS ticket_legacy_archives (channel_id INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS ticket_panel_settings (guild_id INTEGER PRIMARY KEY, no_response INTEGER NOT NULL DEFAULT 15,
            inactivity INTEGER NOT NULL DEFAULT 120, counter INTEGER NOT NULL DEFAULT 0, log_channel INTEGER);
        CREATE TABLE IF NOT EXISTS ticket_panel_tickets (channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL,
            owner_id INTEGER NOT NULL, panel_id INTEGER NOT NULL, number INTEGER NOT NULL, category_name TEXT NOT NULL,
            support_roles TEXT NOT NULL, transcript_id INTEGER, opened INTEGER NOT NULL, last_activity INTEGER NOT NULL,
            creator_sent INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0, retry_after INTEGER NOT NULL DEFAULT 0);
        """)
        try:  # purane DB ke liye column
            await db.conn.execute("ALTER TABLE ticket_config ADD COLUMN panel_channel INTEGER")
        except Exception:
            pass
        async with db.conn.execute("PRAGMA table_info(ticket_panel_settings)") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        if "log_channel" not in columns:
            await db.conn.execute("ALTER TABLE ticket_panel_settings ADD COLUMN log_channel INTEGER")
        await db.conn.commit()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    # ---------------- setup / panel
    @commands.group(name="ticket", aliases=["tickets", "tix"], invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def ticket(self, ctx):
        """Full-featured support ticket system."""
        await ctx.invoke(self.bot.get_command("help"), command="ticket")

    @ticket.group(name='panel', invoke_without_command=True, case_insensitive=True,
                  extras={'perm': 'Administrator'})
    @commands.has_guild_permissions(administrator=True)
    async def t_panel(self, ctx):
        """Manage additional ticket panels."""
        command = self.bot.get_command('ticketpanel')
        if not command:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        await ctx.invoke(command)

    @t_panel.command(name='setup', aliases=['create'])
    @commands.has_guild_permissions(administrator=True)
    async def t_panel_setup(self, ctx):
        """Create an additional ticket panel."""
        command = self.bot.get_command('ticketpanel setup')
        if not command:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        await ctx.invoke(command)

    @t_panel.command(name='list')
    @commands.has_guild_permissions(administrator=True)
    async def t_panel_list(self, ctx):
        """List additional ticket panels."""
        command = self.bot.get_command('ticketpanel list')
        if not command:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        await ctx.invoke(command)

    @t_panel.command(name='manage', aliases=['edit'])
    @commands.has_guild_permissions(administrator=True)
    async def t_panel_manage(self, ctx, panel_id: int):
        """Edit an additional ticket panel."""
        command = self.bot.get_command('ticketpanel manage')
        if not command:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        await ctx.invoke(command, panel_id)

    @t_panel.command(name='send')
    @commands.has_guild_permissions(administrator=True)
    async def t_panel_send(self, ctx, panel_id: int, channel: discord.TextChannel = None):
        """Send an additional ticket panel."""
        command = self.bot.get_command('ticketpanel send')
        if not command:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        await ctx.invoke(command, panel_id, channel)

    @t_panel.command(name='delete')
    @commands.has_guild_permissions(administrator=True)
    async def t_panel_delete(self, ctx, panel_id: int):
        """Delete an additional ticket panel after confirmation."""
        command = self.bot.get_command('ticketpanel delete')
        if not command:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        await ctx.invoke(command, panel_id)

    @ticket.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def t_setup(self, ctx):
        """Design the ticket panel and configure tickets."""
        setup = TicketSetup(ctx, await cfg(ctx.guild.id))
        setup.message = await ctx.send(view=setup.start())

    @ticket.command(name='form', extras={'perm': 'Manage Server', 'usage': 'ticket form <category name or id>'})
    @commands.has_permissions(manage_guild=True)
    async def t_form(self, ctx, *, category: str):
        """Edit the questions asked when a ticket category is opened."""
        entries = await categories(ctx.guild.id)
        value = category.strip()
        explicit_id = value.lower().startswith('id:')
        candidate = value[3:] if explicit_id else value
        matches = [entry for entry in entries if entry['name'].casefold() == value.casefold()]
        if not matches and candidate.isascii() and candidate.isdigit():
            matches = [entry for entry in entries if str(entry['id']) == candidate]
        if len(matches) != 1:
            return await ctx.send(view=error('Category not found or ambiguous. Use an ID from `category list`.'))
        selected = matches[0]
        original = None

        def form_view(questions):
            label = discord.utils.escape_mentions(discord.utils.escape_markdown(selected['name']))
            listed = '\n'.join(f'`{n}.` {discord.utils.escape_mentions(discord.utils.escape_markdown(q))}'
                               for n, q in enumerate(questions, 1)) or 'Default question: Reason'
            async def edit(i):
                if not await permitted(i):
                    return
                current = next((item for item in await categories(ctx.guild.id) if item['id'] == selected['id']), None)
                if current is None:
                    return await i.response.send_message('This category no longer exists.', ephemeral=True)
                fields = [(f'Question {n + 1}', current['questions'][n] if n < len(current['questions']) else '',
                           False, False, 'Add * at the end to require an answer', 256) for n in range(5)]

                async def save(mi, values):
                    if not await permitted(mi):
                        return
                    questions = [item.strip() for item in values if item.strip()]
                    if any(not q.rstrip('*').strip() or len(q.rstrip('*').strip()) > 45 for q in questions):
                        return await mi.response.send_message('Each question must have 1–45 characters before the optional *.', ephemeral=True)
                    async with db.transaction() as connection:
                        cursor = await connection.execute('UPDATE ticket_categories SET questions=? WHERE id=? AND guild_id=?',
                                                          (json.dumps(questions), selected['id'], ctx.guild.id))
                        changed = cursor.rowcount
                    if not changed:
                        return await mi.response.send_message('This category no longer exists.', ephemeral=True)
                    view = form_view(questions)
                    if mi.message:
                        await mi.response.edit_message(view=view)
                    elif original:
                        await mi.response.defer()
                        await original.edit(view=view)
                    else:
                        await mi.response.send_message('Questions saved.', ephemeral=True)
                await i.response.send_modal(TextModal('Ticket Questions', fields, save))

            return panel(ui.TextDisplay(f'### Ticket form · {label}\n{listed}\n-# First question is required; add * to require another.'),
                         sep(), row(button('Edit Questions', edit)))

        async def permitted(interaction):
            if (interaction.user.id != ctx.author.id or interaction.guild_id != ctx.guild.id or
                    not interaction.user.guild_permissions.manage_guild):
                await interaction.response.send_message('This form belongs to its server manager.', ephemeral=True)
                return False
            return True

        original = await ctx.send(view=form_view(selected['questions']))

    @ticket.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def t_reset(self, ctx):
        """Reset basic ticket configuration while preserving ticket history and advanced panels."""
        async def yes(i):
            if i.guild_id != ctx.guild.id or not i.user.guild_permissions.manage_guild:
                return await i.response.send_message('Manage Server permission is required.', ephemeral=True)
            async with db.transaction() as conn:
                async with conn.execute('SELECT MAX(number) FROM tickets WHERE guild_id=?', (i.guild_id,)) as cursor:
                    previous_number = (await cursor.fetchone())[0]
                if previous_number is not None:
                    async with conn.execute('SELECT counter FROM ticket_config WHERE guild_id=?', (i.guild_id,)) as cursor:
                        previous_config = await cursor.fetchone()
                    previous_number = max(previous_number, (previous_config or (0,))[0])
                    await conn.execute('INSERT INTO ticket_panel_settings (guild_id,counter) VALUES (?,?) '
                                       'ON CONFLICT(guild_id) DO UPDATE SET counter=MAX(counter,excluded.counter)',
                                       (i.guild_id, previous_number))
                for table in ("ticket_config", "ticket_categories", "ticket_support"):
                    await conn.execute(f"DELETE FROM {table} WHERE guild_id=?", (i.guild_id,))
                async with conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ticket_panels'") as cursor:
                    panels_table = await cursor.fetchone()
                panels = None
                if panels_table:
                    async with conn.execute("SELECT 1 FROM ticket_panels WHERE guild_id=? LIMIT 1", (i.guild_id,)) as cursor:
                        panels = await cursor.fetchone()
                async with conn.execute("SELECT 1 FROM ticket_panel_tickets WHERE guild_id=? LIMIT 1", (i.guild_id,)) as cursor:
                    history = await cursor.fetchone()
                if not panels and not history and previous_number is None:
                    await conn.execute("UPDATE ticket_panel_settings SET counter=0 WHERE guild_id=?", (i.guild_id,))
            await finish(i, "Ticket configuration has been reset.", ctx.guild)
        await ctx.send(view=confirm_view(ctx, "Reset basic ticket configuration and support roles? Existing tickets, history and additional panels are kept.", "Confirm Reset", yes))

    @ticket.command(name="panelsend", extras={"perm": "Manage Server", "usage": "ticket panelsend [#channel]"})
    @commands.has_permissions(manage_guild=True)
    async def t_panelsend(self, ctx, channel: discord.TextChannel = None):
        """Send the ticket panel to a channel."""
        c = await cfg(ctx.guild.id)
        if not c:
            return await ctx.send(view=error("Tickets are not configured. Run `ticket setup` first."))
        cats = await categories(ctx.guild.id)
        if not cats:
            return await ctx.send(view=error("No categories found. Run `category add` first."))
        if len(cats) > 25:
            return await ctx.send(view=error('At most 25 categories fit in a panel.'))
        channel = channel or (ctx.guild.get_channel(c["panel_channel"]) if c.get("panel_channel") else None) or ctx.channel
        kind = "select" if len(cats) > 5 else c["type"]
        if len(cats) > 25:
            return await ctx.send(view=error('A ticket panel supports up to 25 categories. Reduce the category count before sending.'))
        if any(not category_emoji_valid(category['emoji']) for category in cats):
            return await ctx.send(view=error('A ticket category has an invalid emoji. Update the category before sending.'))
        try:
            await self.send_ticket_panel(channel, c, cats, kind)
        except (discord.HTTPException, KeyError, TypeError, ValueError):
            return await ctx.send(view=error('Could not send the ticket panel. Check its size, emojis and my permissions.'))
        if channel != ctx.channel:
            await ctx.send(view=success(f"Ticket panel sent to {channel.mention}."))

    async def send_ticket_panel(self, channel, c, cats, kind):
        if c["style"] == "embed":
            e = c["data"]["embed"]
            try:
                col = int((e.get("color") or "FFFFFF").lstrip("#"), 16)
            except ValueError:
                col = 0xFFFFFF
            v = ui.View(timeout=None)
            for item in opener_row(cats, kind).children:
                v.add_item(item)
            await channel.send(embed=discord.Embed(title=e.get("title"), description=e.get("description"), color=col),
                               view=v, allowed_mentions=discord.AllowedMentions.none())
        else:
            parts = blocks_to_items(c["data"]["blocks"], opener_row(cats, kind))
            acc = c["data"].get("accent")
            v = ui.LayoutView(timeout=None)
            v.add_item(ui.Container(*parts, accent_colour=int(acc, 16) if acc else None))
            validate_panel_view(v)
            await channel.send(view=v, allowed_mentions=discord.AllowedMentions.none())

    # ---------------- categories
    @commands.group(name="category", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def category(self, ctx):
        """Manage ticket categories."""
        await ctx.invoke(self.bot.get_command("help"), command="category")

    @category.command(name="add", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def cat_add(self, ctx):
        """Add a ticket category (with up to 5 questions)."""
        s = Owned(ctx)
        original = None

        async def allowed(i):
            if (i.user.id != ctx.author.id or i.guild_id != ctx.guild.id or
                    not i.user.guild_permissions.manage_guild):
                await i.response.send_message('This setup belongs to its server manager.', ephemeral=True)
                return False
            return True

        async def update_modal(i, view):
            if i.message:
                await i.response.edit_message(view=view)
            elif original:
                await i.response.defer()
                await original.edit(view=view)
            else:
                await i.response.send_message('Category saved. Run `category list` to view it.', ephemeral=True)

        def add_page():
            async def open_modal(i):
                if not await allowed(i):
                    return
                async def done(mi, vals):
                    if not await allowed(mi):
                        return
                    name, emoji = vals[0].strip(), (vals[1] or "").strip() or None
                    if not name or len(name) > 80 or (emoji and (len(emoji) > 100 or not category_emoji_valid(emoji))):
                        return await mi.response.send_message('Enter a category name of up to 80 characters and a valid emoji.', ephemeral=True)
                    category_id = await db.insert("INSERT INTO ticket_categories (guild_id, name, emoji, questions) VALUES (?, ?, ?, '[]')", mi.guild_id, name, emoji)
                    await update_modal(mi, added_page(category_id, name))
                await i.response.send_modal(TextModal("Add Ticket Category", [("Category name", None, False, True, None, 80), ("Emoji (optional)", None, False, False, None, 100)], done))
            return panel(ui.TextDisplay("### Add Ticket Category\nEnter a name and optional emoji for the\ncategory.\n-# Click Add Category — you can add\n-# questions to it in the next step."),
                         sep(), row(button("Add Category", s.guard(open_modal), discord.ButtonStyle.success)))

        def added_page(cat_id, name):
            async def questions(i):
                if not await allowed(i):
                    return
                async def done(mi, vals):
                    if not await allowed(mi):
                        return
                    qs = [v.strip() for v in vals if v and v.strip()]
                    if any(not q.rstrip('*').strip() or len(q.rstrip('*').strip()) > 45 for q in qs):
                        return await mi.response.send_message('Each question must have 1–45 characters before the optional *.', ephemeral=True)
                    async with db.transaction() as connection:
                        result = await connection.execute("UPDATE ticket_categories SET questions=? WHERE id=? AND guild_id=?", (json.dumps(qs), cat_id, ctx.guild.id))
                        changed = result.rowcount
                    if not changed:
                        return await mi.response.send_message('This category no longer exists.', ephemeral=True)
                    await update_modal(mi, panel(ui.TextDisplay(f"{E.TICK} · **{len(qs)}** question(s) saved for **{name}**."),
                                                 row(button("Add Another Category", s.guard(another), discord.ButtonStyle.primary))))
                await i.response.send_modal(TextModal("Add Questions (up to 5)", [("Question 1 *", None, False, True, "e.g. Describe your issue (add * at end = required)")] +
                                                      [(f"Question {n} (optional)", None, False, False, "Leave blank to skip") for n in range(2, 6)], done))

            async def another(i):
                await i.response.edit_message(view=add_page())
            return panel(ui.TextDisplay(f"### {E.TICK} Category Added\n**{name}** is ready.\n-# Click Add Questions to ask users for info\n-# when they open a ticket in this category."),
                         sep(), row(button("Add Questions", s.guard(questions), discord.ButtonStyle.primary),
                                    button("Add Another Category", s.guard(another))))
        original = await ctx.send(view=add_page())

    @category.command(name="remove", extras={"perm": "Manage Server", "usage": "category remove <name or id>"})
    @commands.has_permissions(manage_guild=True)
    async def cat_remove(self, ctx, *, name: str):
        """Remove a ticket category."""
        value = name.strip()
        explicit_id = value.lower().startswith('id:')
        candidate = value[3:] if explicit_id else value
        r = await db.fetchone("SELECT id,name FROM ticket_categories WHERE guild_id=? AND lower(name)=lower(?)", ctx.guild.id, value)
        if not r and candidate.isascii() and candidate.isdigit() and len(candidate) <= 19 and int(candidate) <= 2**63 - 1:
            r = await db.fetchone("SELECT id,name FROM ticket_categories WHERE guild_id=? AND id=?", ctx.guild.id, int(candidate))
        if not r:
            return await ctx.send(view=error('Category not found. Use a name or an ID from `category list`.'))
        await db.execute("DELETE FROM ticket_categories WHERE id=? AND guild_id=?", r[0], ctx.guild.id)
        display = discord.utils.escape_mentions(discord.utils.escape_markdown(r[1]))
        await ctx.send(view=success(f"Category **{display}** removed. Send the panel again with `ticket panelsend`."))

    @category.command(name="list", extras={"perm": "None"})
    async def cat_list(self, ctx):
        """List ticket categories."""
        cats = await categories(ctx.guild.id)
        body = "\n".join(f"`{c['id']}` {c['emoji'] or ''} **{discord.utils.escape_mentions(discord.utils.escape_markdown(c['name']))}** — {len(c['questions'])} question(s)" for c in cats)
        await ctx.send(view=panel(ui.TextDisplay(f"### Ticket Categories\n{body or 'No categories found. Run `category add` first.'}"), timeout=None))

    # ---------------- support roles
    @commands.group(name="supportrole", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def supportrole(self, ctx):
        """Roles that can see and manage tickets."""
        await ctx.invoke(self.bot.get_command("help"), command="supportrole")

    @supportrole.command(name="add", extras={"perm": "Manage Server", "usage": "supportrole add <@role>"})
    @commands.has_permissions(manage_guild=True)
    async def sr_add(self, ctx, *, role: discord.Role):
        """Add a support role."""
        await db.execute("INSERT OR IGNORE INTO ticket_support VALUES (?, ?)", ctx.guild.id, role.id)
        await ctx.send(view=success(f"{role.mention} is now a support role."))

    @supportrole.command(name="remove", extras={"perm": "Manage Server", "usage": "supportrole remove <@role>"})
    @commands.has_permissions(manage_guild=True)
    async def sr_remove(self, ctx, *, role: discord.Role):
        """Remove a support role."""
        await db.execute("DELETE FROM ticket_support WHERE guild_id=? AND role_id=?", ctx.guild.id, role.id)
        await ctx.send(view=success(f"{role.mention} is no longer a support role."))

    @supportrole.command(name="list", extras={"perm": "None"})
    async def sr_list(self, ctx):
        """List support roles."""
        rows = await db.fetchall("SELECT role_id FROM ticket_support WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=panel(ui.TextDisplay("### Support Roles\n" + ("\n".join(f"<@&{r[0]}>" for r in rows) or "No support roles set.")), timeout=None))

    # ---------------- in-ticket commands
    async def _in_ticket(self, ctx, advanced_staff_only=False, staff_only=False):
        t = await ticket_row(ctx.channel.id)
        if not t:
            await ctx.send(view=error("This command can only be used inside a ticket."))
            return None
        support = await is_support(ctx.author, ctx.channel.id)
        advanced = self.bot.get_cog('TicketPanels')
        staff_required = staff_only or (advanced_staff_only and advanced and await advanced.is_advanced(ctx.channel.id))
        if (ctx.author.id != t["owner"] or staff_required) and not support:
            await ctx.send(view=error("Only support staff can do that."))
            return None
        return t

    @ticket.command(name="claim", extras={"perm": "Support Role"})
    async def t_claim(self, ctx):
        """Claim this ticket."""
        if not (t := await self._in_ticket(ctx, staff_only=True)):
            return
        await self.claim(ctx.channel, ctx.author, t, lambda **kw: ctx.send(**kw))

    @ticket.command(name="unclaim", extras={"perm": "Support Role"})
    async def t_unclaim(self, ctx):
        """Release the claim on an open ticket."""
        t = await self._in_ticket(ctx, staff_only=True)
        if not t or not await is_support(ctx.author, ctx.channel.id):
            return
        if not t['claimed']:
            return await ctx.send(view=error('This ticket is not claimed.'))
        async with db.transaction() as connection:
            cursor = await connection.execute(
                'UPDATE tickets SET claimed_by=NULL WHERE channel_id=? AND guild_id=? AND open=1 AND claimed_by=?',
                (ctx.channel.id, ctx.guild.id, t['claimed']))
            changed = cursor.rowcount
        if not changed:
            return await ctx.send(view=error('The ticket claim changed. Please try again.'))
        await ctx.send(view=success('Ticket claim released.'))

    @ticket.command(name="status", extras={"perm": "Support Role / Ticket Owner"})
    async def t_status(self, ctx):
        """Show the status of the current ticket."""
        t = await self._in_ticket(ctx)
        if not t:
            return
        claim = f'<@{t["claimed"]}>' if t['claimed'] else 'Unclaimed'
        await ctx.send(view=panel(ui.TextDisplay(f'### Ticket #{t["number"]}\n**Owner:** <@{t["owner"]}>\n**Status:** Open\n**Claimed by:** {claim}'), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @ticket.command(name="list", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def t_list(self, ctx):
        """List open tickets visible to you."""
        rows = await db.fetchall('SELECT channel_id,number FROM tickets WHERE guild_id=? AND open=1 ORDER BY number', ctx.guild.id)
        channels = [(ctx.guild.get_channel(cid), number) for cid, number in rows]
        lines = [f'`#{number}` {channel.mention}' for channel, number in channels
                 if channel and channel.permissions_for(ctx.author).view_channel]
        await ctx.send(view=panel(ui.TextDisplay('### Open Tickets\n' + ('\n'.join(lines)[:3500] or 'No visible open tickets.')), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @ticket.command(name="stats", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def t_stats(self, ctx):
        """Show the number of open and closed tickets still recorded."""
        opened, closed = await db.fetchone('SELECT COALESCE(SUM(CASE WHEN open=1 THEN 1 ELSE 0 END),0), '
                                            'COALESCE(SUM(CASE WHEN open=0 THEN 1 ELSE 0 END),0) '
                                            'FROM tickets WHERE guild_id=?', ctx.guild.id)
        await ctx.send(view=panel(ui.TextDisplay(f'### Ticket Statistics\n**Open:** {opened}\n**Closed:** {closed}\n'
                                                '-# Counts include tickets currently recorded by the bot.'), timeout=None))

    @ticket.command(name="reopen", extras={"perm": "Support Role"})
    async def t_reopen(self, ctx):
        """Reopen a closed advanced ticket."""
        advanced = self.bot.get_cog('TicketPanels')
        if not advanced or not await advanced.is_advanced(ctx.channel.id):
            return await ctx.send(view=error('This is not a closed advanced ticket.'))
        if not await is_support(ctx.author, ctx.channel.id):
            return await ctx.send(view=error('Only support staff can reopen tickets.'))
        try:
            await advanced.reopen(ctx.channel, ctx.author)
        except (ValueError, discord.HTTPException) as exc:
            return await ctx.send(view=error(str(exc)[:300] if isinstance(exc, ValueError) else 'Could not reopen the ticket.'))
        await ctx.send(view=success('Ticket reopened.'))

    @ticket.command(name="delete", extras={"perm": "Support Role"})
    async def t_delete(self, ctx):
        """Archive and delete a closed ticket after confirmation."""
        advanced = self.bot.get_cog('TicketPanels')
        is_advanced = advanced and await advanced.is_advanced(ctx.channel.id)
        if not is_advanced and not (await ticket_row(ctx.channel.id) or await ticket_row(ctx.channel.id, closed=True)):
            return await ctx.send(view=error('This is not a ticket.'))
        if not await is_support(ctx.author, ctx.channel.id):
            return await ctx.send(view=error('Only support staff can delete tickets.'))
        if await ticket_row(ctx.channel.id):
            return await ctx.send(view=error('Close the ticket before deleting it.'))
        started = False
        async def yes(i):
            nonlocal started
            if started or i.guild_id != ctx.guild.id or i.channel_id != ctx.channel.id:
                return await i.response.send_message('This action is unavailable.', ephemeral=True)
            started = True
            try:
                await i.response.defer(ephemeral=True, thinking=True)
                if not await is_support(i.user, i.channel_id):
                    started = False
                    return await i.followup.send('Only support staff can delete tickets.', ephemeral=True)
                if is_advanced:
                    delay = await advanced.delete_ticket(i.channel, i.user)
                else:
                    ticket = await ticket_row(i.channel_id, closed=True)
                    if not ticket or ticket['guild'] != i.guild_id:
                        raise ValueError('Close the ticket before deleting it.')
                    async with ticket_open_lock(self.bot, i.guild_id, ticket['owner']):
                        await self.send_transcript(i.channel, refresh=True)
                        await i.channel.delete(reason=f'Ticket deleted by {i.user}')
                    delay = 0
            except ValueError as exc:
                started = False
                return await i.followup.send(str(exc), ephemeral=True)
            except (discord.HTTPException, OSError, sqlite3.Error):
                started = False
                logging.exception('Could not archive and delete ticket %s', i.channel_id)
                return await i.followup.send('Could not archive and delete the ticket.', ephemeral=True)
            text = f'Ticket archived; deletion scheduled in {delay} seconds.' if delay else 'Ticket archived and deleted.'
            with suppress(discord.NotFound):
                await i.followup.send(text, ephemeral=True)
        await ctx.send(view=confirm_view(ctx, 'Archive and delete this ticket?', 'Confirm Delete', yes,
                                         on_cancel_text='Ticket deletion cancelled.'))

    @ticket.command(name='retrydelete', extras={'perm': 'Support Role'})
    async def t_retrydelete(self, ctx):
        """Retry a paused scheduled deletion after fixing its transcript destination."""
        if not await is_support(ctx.author, ctx.channel.id):
            return await ctx.send(view=error('Only support staff can retry ticket deletion.'))
        advanced = self.bot.get_cog('TicketPanels')
        if not advanced or not await advanced.is_advanced(ctx.channel.id):
            return await ctx.send(view=error('This is not an advanced ticket.'))
        async with db.transaction() as connection:
            cursor = await connection.execute(
                'UPDATE ticket_pending_deletions SET attempts=0,last_error=NULL,due=? WHERE channel_id=? AND guild_id=? AND confirmed=1 AND attempts>=5',
                (int(time.time()), ctx.channel.id, ctx.guild.id))
            changed = cursor.rowcount
        if not changed:
            return await ctx.send(view=error('There is no paused deletion for this ticket.'))
        await ctx.send(view=success('Deletion retry scheduled.'))

    @ticket.command(name="close", extras={"perm": "Support Role / Ticket Owner"})
    async def t_close(self, ctx):
        """Close this ticket (saves a transcript)."""
        if await self._in_ticket(ctx):
            ok, outcome = await close_or_report(self.close, ctx.channel, ctx.author)
            if outcome is not ClosedTicket.DELETED:
                await ctx.send(view=close_result_view(ok, outcome), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="tc", extras={"perm": "Support Role / Ticket Owner"})
    @commands.guild_only()
    async def ticket_close_shortcut(self, ctx):
        """Close the current ticket."""
        await ctx.invoke(self.t_close)

    @ticket.command(name="rename", extras={"perm": "Support Role", "usage": "ticket rename <name>"})
    async def t_rename(self, ctx, *, name: str):
        """Rename this ticket."""
        if await self._in_ticket(ctx, advanced_staff_only=True):
            if not 1 <= len(name) <= 100:
                return await ctx.send(view=error('Choose a name between 1 and 100 characters.'))
            try:
                await ctx.channel.edit(name=name)
            except discord.HTTPException:
                return await ctx.send(view=error('Could not rename the ticket.'))
            safe_name = discord.utils.escape_mentions(discord.utils.escape_markdown(name))
            await ctx.send(view=success(f"Ticket renamed to **{safe_name}**."),
                           allowed_mentions=discord.AllowedMentions.none())

    @ticket.command(name="move", extras={"perm": "Support Role", "usage": "ticket move <category>"})
    async def t_move(self, ctx, *, category: discord.CategoryChannel):
        """Move the current ticket without replacing its permissions."""
        if not await self._in_ticket(ctx, staff_only=True):
            return
        if category.guild.id != ctx.guild.id:
            return await ctx.send(view=error('Choose a category in this server.'))
        if (not ctx.guild.me or not category.permissions_for(ctx.author).view_channel or
                not category.permissions_for(ctx.guild.me).view_channel):
            return await ctx.send(view=error('You and I must be able to view that category.'))
        try:
            await ctx.channel.edit(category=category, sync_permissions=False, reason=f'Ticket moved by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('Could not move this ticket. Check my channel permissions.'))
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(category.name))
        await ctx.send(view=success(f'Ticket moved to **{name}**.'), allowed_mentions=discord.AllowedMentions.none())

    @ticket.command(name="transfer", extras={"perm": "Support Role", "usage": "ticket transfer <@user>"})
    async def t_transfer(self, ctx, user: discord.Member):
        """Transfer the claim to another staff member."""
        t = await self._in_ticket(ctx, staff_only=True)
        if not t:
            return
        advanced = self.bot.get_cog('TicketPanels')
        if advanced and not await advanced.claims_enabled(ctx.channel.id):
            return await ctx.send(view=error('Claims are disabled for this ticket panel.'))
        if not await is_support(user, ctx.channel.id):
            return await ctx.send(view=error('Choose a support staff member.'))
        async with db.transaction() as connection:
            cursor = await connection.execute(
                'UPDATE tickets SET claimed_by=? WHERE channel_id=? AND guild_id=? AND open=1 AND claimed_by IS ?',
                (user.id, ctx.channel.id, ctx.guild.id, t['claimed']))
            changed = cursor.rowcount
        if not changed:
            return await ctx.send(view=error('The ticket claim changed. Please try again.'))
        try:
            await ctx.channel.set_permissions(user, view_channel=True, send_messages=True, read_message_history=True)
        except discord.HTTPException:
            async with db.transaction() as connection:
                await connection.execute('UPDATE tickets SET claimed_by=? WHERE channel_id=? AND guild_id=? AND open=1 AND claimed_by=?',
                                         (t['claimed'], ctx.channel.id, ctx.guild.id, user.id))
            logging.exception('Could not update ticket permissions during claim transfer')
            return await ctx.send(view=error('Could not transfer the ticket. Check my channel permissions.'))
        await ctx.send(view=panel(ui.TextDisplay(f"{user.mention}\nThis ticket has been transferred to {user.mention}."), timeout=None))

    @ticket.command(name="adduser", aliases=["add"], extras={"perm": "Support Role", "usage": "ticket adduser <@user>"})
    async def t_adduser(self, ctx, user: discord.Member):
        """Add a user to this ticket."""
        t = await self._in_ticket(ctx, advanced_staff_only=True)
        if not t:
            return
        advanced = self.bot.get_cog('TicketPanels')
        if advanced and await advanced.is_advanced(ctx.channel.id) and user.id in (t['owner'], ctx.guild.me.id):
            return await ctx.send(view=error('Choose a member other than the ticket owner or bot.'))
        try:
            await ctx.channel.set_permissions(user, view_channel=True, send_messages=True, read_message_history=True, attach_files=True)
        except discord.HTTPException:
            return await ctx.send(view=error('Could not change ticket access. Check my channel permissions.'))
        await ctx.send(view=success(f"{user.mention} has been added to the ticket."))

    @ticket.command(name="removeuser", aliases=["remove"], extras={"perm": "Support Role", "usage": "ticket removeuser <@user>"})
    async def t_removeuser(self, ctx, user: discord.Member):
        """Remove a user from this ticket."""
        t = await self._in_ticket(ctx, advanced_staff_only=True)
        if not t:
            return
        if user.id in (t['owner'], ctx.guild.me.id):
            return await ctx.send(view=error('Choose a member other than the ticket owner or bot.'))
        if ctx.author.id == t['owner'] and await is_support(user, ctx.channel.id):
            return await ctx.send(view=error('Only staff can remove another support member.'))
        try:
            await ctx.channel.set_permissions(user, overwrite=None)
        except discord.HTTPException:
            return await ctx.send(view=error('Could not change ticket access. Check my channel permissions.'))
        await ctx.send(view=success(f"{user.mention} has been removed from the ticket."))

    @ticket.command(name="controls", extras={"perm": "Support Role"})
    async def t_controls(self, ctx):
        """Post ticket controls again."""
        advanced = self.bot.get_cog('TicketPanels')
        record = await advanced.ticket(ctx.channel.id) if advanced else None
        if record and record[0] == ctx.guild.id:
            if not await is_support(ctx.author, ctx.channel.id):
                return await ctx.send(view=error('Only support staff can do that.'))
            return await ctx.send(view=advanced.controls(closed=bool(record[10]),
                                                        claims=await advanced.claims_enabled(ctx.channel.id)))
        if not await self._in_ticket(ctx, advanced_staff_only=True):
            return
        controls = ui.ActionRow()
        controls.add_item(ui.Button(label="Close", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="tkt:close"))
        controls.add_item(ui.Button(label="Claim", emoji="🙋", style=discord.ButtonStyle.success, custom_id="tkt:claim"))
        await ctx.send(view=panel(ui.TextDisplay("Ticket controls"), controls, timeout=None))

    @ticket.command(name="create", aliases=["open", "new"], extras={"perm": "None"})
    async def t_create(self, ctx):
        """Open a ticket using the first additional panel."""
        advanced = self.bot.get_cog('TicketPanels')
        if not advanced:
            return await ctx.send(view=error('Additional ticket panels are unavailable.'))
        row_ = await db.fetchone('SELECT id FROM ticket_panels WHERE guild_id=? AND deleted=0 ORDER BY id LIMIT 1', ctx.guild.id)
        if not row_:
            return await ctx.send(view=error('Set up an additional ticket panel first.'))
        async def send(text, **kwargs):
            await ctx.send(view=panel(ui.TextDisplay(text), timeout=None), allowed_mentions=discord.AllowedMentions.none())
        interaction = SimpleNamespace(guild=ctx.guild, user=ctx.author, followup=SimpleNamespace(send=send))
        await advanced.open_ticket(interaction, row_[0], 0)

    @ticket.command(name="log", extras={"perm": "Manage Server", "usage": "ticket log <channel|off>"})
    @commands.has_permissions(manage_guild=True)
    async def t_log(self, ctx, destination: str):
        """Set the default ticket transcript channel."""
        channel = None
        if destination.lower() != 'off':
            try:
                channel = await commands.TextChannelConverter().convert(ctx, destination)
            except commands.BadArgument:
                return await ctx.send(view=error('Choose a text channel or use `ticket log off`.'))
            actor_perms, bot_perms = channel.permissions_for(ctx.author), channel.permissions_for(ctx.guild.me)
            if not actor_perms.view_channel or not bot_perms.view_channel or not bot_perms.send_messages or not bot_perms.attach_files:
                return await ctx.send(view=error('You must be able to view the channel and I need permission to send attachments there.'))
        channel_id = channel.id if channel else None
        advanced = self.bot.get_cog('TicketPanels')
        if advanced:
            async with advanced.transaction():
                await advanced.conn.execute('UPDATE ticket_config SET log_channel=? WHERE guild_id=?', (channel_id, ctx.guild.id))
                await advanced.conn.execute('INSERT INTO ticket_panel_settings (guild_id,log_channel) VALUES (?,?) '
                                            'ON CONFLICT(guild_id) DO UPDATE SET log_channel=excluded.log_channel', (ctx.guild.id, channel_id))
        elif await cfg(ctx.guild.id):
            await db.execute('UPDATE ticket_config SET log_channel=? WHERE guild_id=?', channel_id, ctx.guild.id)
        else:
            return await ctx.send(view=error('Tickets are not configured.'))
        await ctx.send(view=success(f'Transcript channel set to {channel.mention}.' if channel else 'Default transcript channel cleared.'),
                       allowed_mentions=discord.AllowedMentions.none())

    @ticket.command(name="transcript", extras={"perm": "Support Role"})
    async def t_transcript(self, ctx):
        """Archive a closed ticket in the configured transcript channel."""
        if not await is_support(ctx.author, ctx.channel.id):
            return await ctx.send(view=error('Only support staff can archive closed tickets.'))
        advanced = self.bot.get_cog('TicketPanels')
        try:
            if advanced and await advanced.is_advanced(ctx.channel.id):
                sent = await advanced.retry_transcript(ctx.channel)
            else:
                row = await ticket_row(ctx.channel.id, closed=True)
                if not row or row['guild'] != ctx.guild.id:
                    raise ValueError('Close the ticket before creating a transcript.')
                async with ticket_open_lock(self.bot, ctx.guild.id, row['owner']):
                    sent = await self.send_transcript(ctx.channel)
        except ValueError as exc:
            return await ctx.send(view=error(str(exc)))
        except (discord.HTTPException, OSError):
            return await ctx.send(view=error('Could not post the transcript. Check the transcript channel and bot permissions.'))
        await ctx.send(view=success('Transcript posted in the transcript channel.' if sent else 'The transcript is already archived.'))

    # ---------------- core actions
    async def open_ticket(self, i: discord.Interaction, cat_id: int, answers=None):
        async with ticket_open_lock(self.bot, i.guild.id, i.user.id):
            return await self._open_ticket(i, cat_id, answers)

    async def _open_ticket(self, i: discord.Interaction, cat_id: int, answers=None):
        g = i.guild
        c = await cfg(g.id)
        cat = next((x for x in await categories(g.id) if x["id"] == cat_id), None)
        if not c or not cat:
            return await i.followup.send("This ticket category no longer exists.", ephemeral=True)
        existing = await open_ticket_channels(g, i.user.id)
        if existing:
            return await i.followup.send(f"You already have an open ticket: <#{existing[0]}>", ephemeral=True)
        num = await next_ticket_number(self.bot, g.id)
        ow = {g.default_role: discord.PermissionOverwrite(view_channel=False),
              g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
              i.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True)}
        for (rid,) in await db.fetchall("SELECT role_id FROM ticket_support WHERE guild_id=?", g.id):
            if role := g.get_role(rid):
                ow[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        parent = g.get_channel(c["parent"]) if c["parent"] else None
        ch = await g.create_text_channel(f"ticket-{num:03d}", overwrites=ow, category=parent if isinstance(parent, discord.CategoryChannel) else None,
                                         topic=f"Ticket of {i.user} ({i.user.id}) • {cat['name']}")
        try:
            await db.execute("INSERT INTO tickets (channel_id, guild_id, owner_id, number, category_id) VALUES (?, ?, ?, ?, ?)", ch.id, g.id, i.user.id, num, cat_id)
        except sqlite3.Error:
            try:
                await ch.delete(reason='Ticket could not be saved')
            except discord.HTTPException:
                logging.exception('Could not remove unsaved ticket channel %s', ch.id)
            raise
        parts = [ui.TextDisplay(f"## {cat['emoji'] or '🎫'} {cat['name']}\nHello {i.user.mention}, support will be with you shortly.\n-# Ticket #{num:03d}")]
        attachment = None
        if answers:
            details = "\n".join(f"**{q}**\n{a or '—'}" for q, a in answers)
            if len(details) + len(parts[0].content) + 40 > 4000:
                attachment = discord.File(io.BytesIO(details.encode()), filename='ticket-answers.txt')
                parts += [sep(), ui.TextDisplay('### Information Provided by User'), ui.File(media='attachment://ticket-answers.txt')]
            else:
                parts += [sep(), ui.TextDisplay("### Information Provided by User\n" + details)]
        controls = ui.ActionRow()
        controls.add_item(ui.Button(label="Close", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="tkt:close"))
        controls.add_item(ui.Button(label="Claim", emoji="🙋", style=discord.ButtonStyle.success, custom_id="tkt:claim"))
        parts += [sep(), controls]
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(*parts, accent_colour=ACCENT))
        try:
            kwargs = {'file': attachment} if attachment else {}
            await ch.send(view=v, allowed_mentions=discord.AllowedMentions.none(), **kwargs)
        except (discord.HTTPException, OSError, ValueError):
            try:
                await ch.delete(reason='Could not post ticket controls')
            except discord.HTTPException:
                logging.exception('Could not remove incomplete ticket channel %s', ch.id)
            await db.execute('DELETE FROM tickets WHERE channel_id=? AND guild_id=?', ch.id, g.id)
            raise
        finally:
            if attachment:
                attachment.close()
        await i.followup.send(f"{E.TICK} Your ticket has been created: {ch.mention}", ephemeral=True)

    async def claim(self, channel, member, t, send):
        advanced = self.bot.get_cog('TicketPanels')
        if advanced and not await advanced.claims_enabled(channel.id):
            return await send(view=error('Claims are disabled for this ticket panel.'))
        async with db.transaction() as connection:
            cursor = await connection.execute(
                "UPDATE tickets SET claimed_by=? WHERE channel_id=? AND open=1 AND claimed_by IS NULL",
                (member.id, channel.id))
            changed = cursor.rowcount
        if not changed:
            return await send(view=error('This ticket is already claimed or closed.'))
        await send(view=panel(ui.TextDisplay(f"<@{t['owner']}>\nYour ticket has been claimed by {member.mention}\nPlease be patient!"), timeout=None))

    async def send_transcript(self, channel, *, refresh=False):
        t = await ticket_row(channel.id, closed=True)
        g = channel.guild
        if not t or t['guild'] != g.id:
            raise ValueError('Close the ticket before creating a transcript.')
        if not refresh and await db.fetchone('SELECT 1 FROM ticket_legacy_archives WHERE channel_id=?', channel.id):
            return False
        c = await cfg(g.id)
        log = g.get_channel(c['log']) if c and c['log'] else None
        if not log or log.id == channel.id:
            raise ValueError('Configure a separate transcript channel first.')
        category = next((item['name'] for item in await categories(g.id) if item['id'] == t['category']), 'Unknown')
        fname = f"transcript-{t['number']:03d}.html"
        view = panel(ui.TextDisplay(f"## Ticket Transcript\n**Ticket Category** {discord.utils.escape_markdown(category)}"), timeout=None)
        view.add_item(ui.File(media=f"attachment://{fname}"))
        with await transcript.build(channel, f"{g.name} • ticket-{t['number']:03d}", f"Category: {category} • Owner ID: {t['owner']}") as data:
            attachment = discord.File(data, fname)
            try:
                await log.send(view=view, file=attachment, allowed_mentions=discord.AllowedMentions.none())
            finally:
                attachment.close()
        await db.execute('INSERT OR IGNORE INTO ticket_legacy_archives VALUES (?)', channel.id)
        return True

    async def close(self, channel, by):
        advanced = self.bot.get_cog('TicketPanels')
        if advanced and await advanced.is_advanced(channel.id):
            return await advanced.close(channel, by, automatic=False)
        t = await ticket_row(channel.id)
        if not t or t['guild'] != channel.guild.id:
            raise TicketCloseError('This ticket is already closed or unavailable.')
        async with ticket_open_lock(self.bot, channel.guild.id, t['owner']):
            if not await ticket_row(channel.id):
                raise TicketCloseError('This ticket is already closed or unavailable.')
            owner, previous = owner_overwrite(channel, t['owner'])
            overwrite = discord.PermissionOverwrite.from_pair(*previous.pair())
            overwrite.view_channel = overwrite.send_messages = False
            await set_owner_overwrite(channel, t['owner'], owner, overwrite, reason='Ticket closed')
            try:
                await db.execute("UPDATE tickets SET open=0 WHERE channel_id=?", channel.id)
            except Exception:
                try:
                    await set_owner_overwrite(channel, t['owner'], owner, previous if not previous.is_empty() else None,
                                              reason='Ticket close failed')
                except Exception:
                    logging.exception('Could not restore ticket %s permissions after close failure', channel.id)
                raise
            try:
                await self.send_transcript(channel)
            except Exception:
                logging.warning('Ticket %s closed without an archive; its channel was retained.', channel.id, exc_info=True)
                try:
                    await channel.send(view=close_result_view(True, ClosedTicket.RETAINED),
                                       allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    logging.warning('Could not notify staff about the transcript failure for ticket %s.', channel.id)
                return ClosedTicket.RETAINED
            return ClosedTicket.ARCHIVED

    # ---------------- button / menu handler (restart ke baad bhi chalta hai)
    @commands.Cog.listener()
    async def on_interaction(self, i: discord.Interaction):
        if i.type != discord.InteractionType.component:
            return
        cid = (i.data or {}).get("custom_id", "")
        if not cid.startswith("tkt:"):
            return
        if cid in ("tkt:select",) or cid.startswith("tkt:open:"):
            try:
                cat_id = int(i.data["values"][0]) if cid == "tkt:select" else int(cid.split(":")[2])
                if not 0 < cat_id <= 2**63 - 1:
                    raise ValueError('Invalid category.')
            except (ValueError, IndexError, KeyError, TypeError):
                return await i.response.send_message('Invalid ticket category.', ephemeral=True)
            cat = next((x for x in await categories(i.guild_id) if x["id"] == cat_id), None)
            if not cat:
                return await i.response.send_message("This ticket category no longer exists.", ephemeral=True)
            qs = cat["questions"] or ["Reason"]

            async def done(mi, vals):
                await mi.response.defer(ephemeral=True, thinking=True)
                try:
                    await self.open_ticket(mi, cat_id, list(zip([q.rstrip("*").strip() for q in qs], vals)))
                except (discord.HTTPException, OSError, sqlite3.Error):
                    logging.exception('Basic ticket creation failed')
                    await mi.followup.send('Could not complete ticket creation. Contact staff before retrying.', ephemeral=True)
            fields = [(q.rstrip("*").strip(), None, True, q.endswith("*") or n == 0, None, 1000) for n, q in enumerate(qs[:5])]
            return await i.response.send_modal(TextModal("Open a Ticket" if not cat["questions"] else cat["name"], fields, done))
        if cid == "tkt:transcript":
            return await i.response.send_message('Transcripts are posted in the configured channel after closing the ticket.', ephemeral=True)
        t = await ticket_row(i.channel_id)
        if not t:
            return await i.response.send_message("This ticket is already closed.", ephemeral=True)
        if cid == "tkt:claim":
            if not await is_support(i.user, i.channel_id):
                return await i.response.send_message("Only support staff can claim tickets.", ephemeral=True)
            await i.response.defer()
            await self.claim(i.channel, i.user, t, lambda **kw: i.followup.send(**kw))
        elif cid == "tkt:close":
            if i.user.id != t["owner"] and not await is_support(i.user, i.channel_id):
                return await i.response.send_message("You can't close this ticket.", ephemeral=True)
            await i.response.defer(ephemeral=True, thinking=True)
            ok, outcome = await close_or_report(self.close, i.channel, i.user)
            try:
                await i.followup.send(view=close_result_view(ok, outcome), ephemeral=True)
            except discord.NotFound:
                if outcome is not ClosedTicket.DELETED:
                    raise


async def setup(bot):
    await bot.add_cog(Tickets(bot))
