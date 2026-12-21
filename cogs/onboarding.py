"""Guided, opt-in setup for a server's existing Liability modules."""
import asyncio
import json
import logging
import os
import time
import weakref
from types import SimpleNamespace

import discord
from discord import ui
from discord.ext import commands

from cogs.automod import AutomodSetup
from cogs.security import PunishmentSelect, antinuke_row
from cogs.ticketpanels import initial_panel
from utils import db, emojis as E
from utils.checks import is_extraowner
from utils.components import row
from utils.ui import DOCS_URL, SUPPORT_URL, box, error, link_row, neutral_box, sep

MODULES = {
    'moderation': 'Moderation', 'voice': 'VoiceMaster', 'filters': 'AutoMod filters',
    'antinuke': 'Antinuke', 'tickets': 'Tickets',
}
FILTERS = ['spam', 'caps', 'emoji', 'scam']
NO_PINGS = discord.AllowedMentions.none()


def welcome_card(guild, prefix):
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(guild.name))
    prefix = prefix.replace('`', '\\`')
    return box(
        ui.TextDisplay(
            f'thank you for adding **liability** to **{name}** ♡\n'
            'liability is a multipurpose discord bot for moderation, voice channels and your community. '
            f'if anything goes wrong, [come to our support server and we’ll help you]({SUPPORT_URL}).\n\n'
            f'**liability’s prefix is:** `{prefix}` if you’d like to change it, run '
            f'`{prefix}prefix set (prefix)` and **make sure** the bot has the permissions it needs.'),
        sep(),
        ui.Section(ui.TextDisplay("### let's get set up ♡\nset up moderation, VoiceMaster, filters and antinuke "
                                  "all at once. you pick the channels and categories."),
                   accessory=ui.Button(label='automatic setup', custom_id='onboard:setup',
                                       style=discord.ButtonStyle.primary)),
        ui.TextDisplay(f'-# prefer commands? run `{prefix}setup`, `{prefix}voicemaster setup`, '
                       f'`{prefix}automod setup` or `{prefix}antinuke config`.'),
        sep(),
        row(ui.Button(label='Start here', custom_id='onboard:help'),
            ui.Button(label='documentation', url=DOCS_URL)),
        link_row(('discord server', SUPPORT_URL, None)),
    )


def progress_card(status, *, complete=None, persona='default', options=()):
    titles = {None: 'Setting things up', False: 'Setup needs attention',
              True: 'setup complete ♡' if persona == 'cute' else 'Setup complete'}
    lines = '\n'.join(f'-# {line}' for line in status.values())
    controls = [ui.Button(label=label, custom_id=f'onboard:{key}') for key, label in options]
    return box(ui.TextDisplay(f'## {titles[complete]}\n{lines}'), *((sep(), row(*controls)) if controls else ()))


def already_used(user):
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay(
        f'{E.UI_SETUP_USED} <@{user.id}> · automatic setup was already used for this server'),
        accent_colour=0xFFE49A))
    return view


class AutomaticSetup(ui.Modal, title='Automatic Setup'):
    def __init__(self, cog, interaction, allow_antinuke):
        super().__init__(timeout=300)
        self.cog = cog
        self.guild_id = interaction.guild_id
        self.user_id = interaction.user.id

        def add(label, description, component):
            self.add_item(ui.Label(text=label, description=description, component=component))
            return component

        self.modules = add('What should I set up?', 'Pick one or more. Everything else keeps its defaults.', ui.Select(
            max_values=len(MODULES) if allow_antinuke else len(MODULES) - 1, options=[
                discord.SelectOption(label=label, value=key, default=key != 'tickets')
                for key, label in MODULES.items() if key != 'antinuke' or allow_antinuke]))
        self.log_channel = add('Log channel', 'Leave empty and I will create one for you.', ui.ChannelSelect(
            channel_types=[discord.ChannelType.text], required=False, min_values=0))
        self.category = add('VoiceMaster category', 'Leave empty and I will create one for you.', ui.ChannelSelect(
            channel_types=[discord.ChannelType.category], required=False, min_values=0))
        self.ticket_mode = add('How should tickets open?', 'Only used when Tickets is picked above.', ui.Select(
            required=False, min_values=0, options=[discord.SelectOption(label='Channels', value='channels', default=True)]))
        self.persona = add('Persona', 'How liability talks in this setup.', ui.Select(
            required=False, min_values=0, options=[
                discord.SelectOption(label='Default', value='default', default=True),
                discord.SelectOption(label='Cute', value='cute'),
            ]))

    async def on_submit(self, interaction):
        if (interaction.guild_id != self.guild_id or interaction.user.id != self.user_id
                or not administrator(interaction)):
            return await interaction.response.send_message(view=error("This setup belongs to its administrator."),
                                                           ephemeral=True)
        await self.cog.run_setup(interaction, self.modules.values, channel_id(self.log_channel),
                                 channel_id(self.category), next(iter(self.persona.values), 'default'))

    async def on_error(self, interaction, exc):
        logging.error('Automatic setup failed', exc_info=exc)
        sender = interaction.followup if interaction.response.is_done() else interaction.response
        send = sender.send if interaction.response.is_done() else sender.send_message
        await send(view=error('Setup could not finish. Check my permissions and try again.'), ephemeral=True)


def channel_id(select):
    return next((value.id for value in select.values), None)


def administrator(interaction):
    return bool(interaction.guild and interaction.user.guild_permissions.administrator)


def can_send(channel, member):
    perms = channel.permissions_for(member)
    return perms.view_channel and perms.send_messages


class Onboarding(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.execute('CREATE TABLE IF NOT EXISTS onboarding_setup (guild_id INTEGER PRIMARY KEY, persona TEXT NOT NULL)')
        await db.execute('CREATE TABLE IF NOT EXISTS onboarding_steps (guild_id INTEGER NOT NULL, module TEXT NOT NULL, '
                         'result TEXT NOT NULL, PRIMARY KEY(guild_id,module))')

    async def completed(self, guild_id):
        return await db.fetchone('SELECT persona FROM onboarding_setup WHERE guild_id=?', guild_id)

    async def prefix(self, guild_id):
        return await db.get_prefix(guild_id) or os.getenv('DEFAULT_PREFIX') or ','

    async def send_welcome(self, guild):
        destinations = list(guild.text_channels)
        if guild.system_channel:
            destinations.insert(0, guild.system_channel)
        seen = set()
        view = welcome_card(guild, await self.prefix(guild.id))
        for channel in destinations:
            if channel.id in seen or not can_send(channel, guild.me):
                continue
            seen.add(channel.id)
            try:
                await channel.send(view=view, allowed_mentions=NO_PINGS)
                return True
            except discord.HTTPException:
                continue
        return False

    @commands.command(name='automaticsetup', aliases=['autosetup'])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def automaticsetup(self, ctx):
        """Open the server setup guide."""
        await ctx.send(view=welcome_card(ctx.guild, await self.prefix(ctx.guild.id)), allowed_mentions=NO_PINGS)

    async def can_configure_antinuke(self, interaction):
        return (interaction.user.id == interaction.guild.owner_id
                or await is_extraowner(interaction.guild_id, interaction.user.id))

    @commands.Cog.listener()
    async def on_interaction(self, i):
        if i.type != discord.InteractionType.component or not i.guild:
            return
        action = (i.data or {}).get('custom_id')
        if action not in ('onboard:help', 'onboard:setup', 'onboard:filters', 'onboard:antinuke'):
            return
        if action == 'onboard:help':
            prefix = await self.prefix(i.guild_id)
            return await i.response.send_message(view=neutral_box(ui.TextDisplay(
                f'### Start here\n`{prefix}help` · Browse commands\n`{prefix}setup` · Moderation\n'
                f'`{prefix}voicemaster setup` · VoiceMaster\n`{prefix}automod setup` · Filters\n'
                f'`{prefix}antinuke config` · AntiNuke\n`{prefix}ticketpanel setup` · Tickets')),
                ephemeral=True, allowed_mentions=NO_PINGS)
        if not administrator(i):
            return await i.response.send_message(view=error('You need Administrator to configure setup.'), ephemeral=True)
        if action == 'onboard:setup':
            if await self.completed(i.guild_id):
                return await i.response.send_message(view=already_used(i.user), ephemeral=True, allowed_mentions=NO_PINGS)
            return await i.response.send_modal(AutomaticSetup(self, i, await self.can_configure_antinuke(i)))
        if action == 'onboard:filters':
            cog = self.bot.get_cog('Automod')
            if cog:
                class Filters(AutomodSetup):
                    def guard(self, callback):
                        async def authorized(interaction):
                            if not administrator(interaction) or interaction.guild_id != i.guild_id:
                                return await interaction.response.send_message(
                                    view=error('You need Administrator to configure filters.'), ephemeral=True)
                            await callback(interaction)
                        return super().guard(authorized)

                ctx = SimpleNamespace(author=i.user, bot=self.bot, guild=i.guild)
                return await i.response.send_message(
                    view=Filters(ctx, await cog.cfg(i.guild_id, fresh=True)).start(), ephemeral=True)
        if action == 'onboard:antinuke' and await self.can_configure_antinuke(i):
            state = await antinuke_row(i.guild_id)
            if state:
                return await i.response.send_message(view=box(
                    ui.TextDisplay(f'### Antinuke options\nCurrent punishment: **{state[1]}**'),
                    sep(), row(PunishmentSelect(i.user.id))), ephemeral=True)
        await i.response.send_message(view=error('These settings are unavailable to you.'), ephemeral=True)

    async def run_setup(self, interaction, selected, log_id, category_id, persona):
        await interaction.response.defer(ephemeral=True, thinking=True)
        gid = interaction.guild_id
        lock = self.locks.setdefault(gid, asyncio.Lock())
        async with lock:
            if await self.completed(gid):
                return await interaction.edit_original_response(view=already_used(interaction.user),
                                                                allowed_mentions=NO_PINGS)
            selected = tuple(key for key in MODULES if key in selected)
            if not selected:
                return await interaction.edit_original_response(view=error('Pick at least one module.'))
            messages = {key: f'{MODULES[key]} — waiting' for key in selected}
            first = selected[0]
            messages[first] = f'{MODULES[first]} — working on it'
            progress = await interaction.channel.send(view=progress_card(messages), allowed_mentions=NO_PINGS)
            done = []
            for key in selected:
                saved = await db.fetchone('SELECT result FROM onboarding_steps WHERE guild_id=? AND module=?', gid, key)
                if saved:
                    messages[key] = saved[0]
                    done.append(key)
                    continue
                if key != first:
                    messages[key] = f'{MODULES[key]} — working on it'
                    await self.update_progress(progress, messages)
                try:
                    messages[key] = await self.configure(key, interaction, log_id, category_id)
                except ValueError as exc:
                    messages[key] = f'{MODULES[key]} — {exc}'
                except discord.HTTPException:
                    logging.exception('Automatic setup could not configure %s for guild %s', key, gid)
                    messages[key] = f'{MODULES[key]} — Discord rejected setup. Check my permissions and try again.'
                else:
                    await db.execute('INSERT INTO onboarding_steps (guild_id,module,result) VALUES (?,?,?) '
                                     'ON CONFLICT DO NOTHING', gid, key, messages[key])
                    done.append(key)
            complete = len(done) == len(selected)
            if complete:
                await db.execute('INSERT INTO onboarding_setup (guild_id, persona) VALUES (?, ?) ON CONFLICT DO NOTHING',
                                 gid, persona)
            options = [(key, label) for key, label in (('filters', 'choose filters'), ('antinuke', 'antinuke options'))
                       if key in done]
            if persona == 'cute':
                messages['persona'] = 'Persona — switched to **Cute**'
            await self.update_progress(progress, messages)
            await interaction.edit_original_response(view=progress_card(messages, complete=complete, persona=persona,
                                                                         options=options),
                                                     allowed_mentions=NO_PINGS)

    @staticmethod
    async def update_progress(message, statuses):
        try:
            await message.edit(view=progress_card(statuses), allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            logging.warning('Could not edit automatic setup progress for guild %s', message.guild.id)

    async def configure(self, key, i, log_id, category_id):
        guild, gid = i.guild, i.guild_id
        perms = guild.me.guild_permissions
        if key == 'moderation':
            cog = self.bot.get_cog('JailSetup')
            if not cog or not perms.manage_roles or not perms.manage_channels:
                raise ValueError('I need Manage Roles and Manage Channels.')
            log = guild.get_channel(log_id) if log_id else None
            if log_id and (not isinstance(log, discord.TextChannel) or not can_send(log, guild.me)
                           or not log.permissions_for(i.user).view_channel):
                raise ValueError('Choose a log channel we can both access and I can write to.')
            _, _, target, _, failed = await cog.configure(guild, i.user, log_channel=log, automatic=True)
            if failed:
                raise ValueError(f'I could not update {failed} channel(s). Check my channel permissions.')
            logging_cog = self.bot.get_cog('Logging')
            if logging_cog:
                await db.execute('INSERT INTO logging (guild_id,enabled,mod) VALUES (?,1,?) ON CONFLICT DO NOTHING',
                                 gid, target.id)
                logging_cog.cache.pop(gid, None)
            cases = self.bot.get_cog('CaseBook')
            if cases:
                number = await cases.record(gid, 'setup', i.user.id, i.user.id, 'Moderation setup completed')
                await target.send(view=neutral_box(ui.TextDisplay(
                    f'### Set up\n> Moderation setup completed\n-# By <@{i.user.id}>\n'
                    f'-# <t:{int(time.time())}:f> · Case `{number}`')), allowed_mentions=NO_PINGS)
            return 'Moderation — setup completed'
        if key == 'voice':
            cog = self.bot.get_cog('VoiceMaster')
            if not cog or not perms.manage_channels or not perms.move_members:
                raise ValueError('I need Manage Channels and Move Members.')
            category = guild.get_channel(category_id) if category_id else None
            if category_id and (not isinstance(category, discord.CategoryChannel)
                                or not category.permissions_for(i.user).view_channel
                                or not category.permissions_for(guild.me).manage_channels):
                raise ValueError('Choose a VoiceMaster category I can manage.')
            creator = await cog.setup_workspace(guild, category)
            return ('VoiceMaster — hub, interface and category ready' if creator
                    else 'VoiceMaster — existing configuration kept')
        if key == 'filters':
            cog = self.bot.get_cog('Automod')
            if not cog or not perms.manage_messages:
                raise ValueError('I need Manage Messages.')
            if await cog.cfg(gid, fresh=True):
                return 'AutoMod — existing configuration kept'
            await db.execute('INSERT INTO automod (guild_id,enabled,modules,punishment) VALUES (?,1,?,?) ON CONFLICT DO NOTHING',
                             gid, json.dumps(FILTERS), 'delete')
            cog.cache.pop(gid, None)
            return 'AutoMod — 4 filters enabled'
        if key == 'antinuke':
            if not await self.can_configure_antinuke(i):
                raise ValueError('Only the server owner or an extra owner can configure this.')
            if not self.bot.get_cog('Security') or not perms.view_audit_log:
                raise ValueError('I need View Audit Log.')
            if await antinuke_row(gid):
                return 'Antinuke — existing configuration kept'
            await db.execute('INSERT INTO antinuke (guild_id,enabled,punishment) VALUES (?,1,?) ON CONFLICT DO NOTHING',
                             gid, 'warn')
            return 'Antinuke — on in warning mode. Pick a stronger punishment in Antinuke options.'
        if key == 'tickets':
            return await self.configure_tickets(i)
        raise ValueError('Unknown module.')

    async def configure_tickets(self, i):
        guild = i.guild
        cog = self.bot.get_cog('TicketPanels')
        if not cog or not guild.me.guild_permissions.manage_channels:
            raise ValueError('I need Manage Channels.')
        advanced = await db.fetchone('SELECT 1 FROM ticket_panels WHERE guild_id=? AND deleted=0', guild.id)
        legacy = await db.fetchone('SELECT 1 FROM ticket_config WHERE guild_id=?', guild.id)
        if advanced or legacy:
            return 'Tickets — existing configuration kept'
        archive = await guild.create_text_channel('ticket-transcripts', overwrites={
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
        }, reason='Automatic ticket setup')
        panel_id = None
        try:
            data = initial_panel()
            data.update(transcript=archive.id, panel_channel=i.channel.id)
            panel_id = await db.insert('INSERT INTO ticket_panels (guild_id,data) VALUES (?,?)', guild.id, json.dumps(data))
            await i.channel.send(view=cog.panel_view(panel_id, data), allowed_mentions=NO_PINGS)
        except Exception:
            if panel_id is not None:
                await db.execute('DELETE FROM ticket_panels WHERE id=? AND guild_id=?', panel_id, guild.id)
            try:
                await archive.delete(reason='Incomplete automatic ticket setup')
            except discord.HTTPException:
                pass
            raise
        return 'Tickets — channel panel and private transcript archive ready'


async def setup(bot):
    await bot.add_cog(Onboarding(bot))
