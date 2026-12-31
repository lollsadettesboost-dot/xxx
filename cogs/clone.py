"""Owner-controlled, additive copying of server structures."""
import asyncio
import io
import logging
import random
import re
import weakref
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

MEDIA_EXT = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif|png|jpg|jpeg|webp|heic)$', re.I)
VIDEO_EXT = re.compile(r'\.(?:mp4|mov|webm|mkv|avi|gif)$', re.I)
URLS = re.compile(r'https?://[^\s<>"\')\]]+', re.I)
CLONE_TOGGLES = (('Roles', 'noroles', True), ('Categories', 'nocategories', True),
                 ('Channels', 'nochannels', True), ('Permissions', 'nopermissions', True),
                 ('Media', 'messages', False))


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
                ('Distribute videos', 'paid'), ('Webhooks', 'webhooks'), ('Stop media copy', 'stop'),
                ('Hide channels', 'hide'), ('Restore visibility', 'unhide'))])

        async def choose(interaction):
            if not await self.allowed(interaction):
                return
            action = select.values[0]
            fields = {
                'server': [('Source server ID', '', False, True), ('Target server ID', '', False, True),
                           ('Options', ' '.join(sorted(self.options)), False, False, 'noroles nocategories nochannels')],
                'category': [('Source server ID', '', False, True), ('Target server ID', '', False, True),
                             ('Source category ID', '', False, True), ('Target category ID', '', False, False)],
                'media': [('Source channel ID', '', False, True), ('Target channel ID', '', False, True),
                          ('Naming options', '', False, False, 'prefix mode padding start extension')],
                'paid': [('Source server ID', '', False, True), ('Target server ID', '', False, True),
                         ('First target channel ID', '', False, True), ('Second target channel ID', '', False, True),
                         ('Naming options', '', False, False, 'prefix mode padding start extension')],
                'stop': [('Target channel ID', '', False, True)],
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
                    return await self.run(i, callback, *ids, int(destination) if destination else None)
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
        toggles = ui.ActionRow()
        for label, option, default in CLONE_TOGGLES:
            enabled = default != (option in self.options)
            control = ui.Button(label=label, style=discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary)
            async def toggle(interaction, key=option):
                if await self.allowed(interaction):
                    self.options.symmetric_difference_update({key})
                    await interaction.response.edit_message(view=await self.view())
            control.callback = toggle
            toggles.add_item(control)
        return panel(banner('liability'), header(self.ctx.guild, '> Configure a copy.'), sep(),
                     ui.TextDisplay('### Clone\nChoose an action. Existing destination content is kept. '
                                    'Use the buttons to choose what Full Server Clone copies. '
                                    'Copying or changing visibility requires confirmation.'), sep(), row(select), toggles)


class Clone(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()
        self.media_stops = {}

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS clone_hidden_channels (guild_id INTEGER, channel_id INTEGER PRIMARY KEY, previous INTEGER)')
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
                                              '`clone category <source server ID> <target server ID> <category ID> [target category ID]`\n'
                                              '`clone webhooks <source channel ID> <target channel ID>`\n'
                                              '`clone media <source channel ID> <target channel ID> [prefix mode padding start extension]`\n'
                                              '`clone paid <source server ID> <target server ID> <target channel 1 ID> <target channel 2 ID> [prefix mode padding start extension]`\n'
                                              '`clone stop <target channel ID>`\n'
                                              '`clone hide <server ID> [count]` · `clone unhide <server ID>`\n'
                                              '-# Options: noroles, nocategories, nochannels, nopermissions, duplicates, messages. '
                                              'Rename modes: prefix, numbered, replace, suffix. Extensions: keep, mp4, mov, webm. Confirmation is required.')))

    @clone.command(name='server')
    @commands.is_owner()
    async def clone_server(self, ctx, source_id: int, target_id: int, *, options: str = ''):
        selected = {item.lower() for item in options.split()}
        if selected - {'noroles', 'nocategories', 'nochannels', 'nopermissions', 'duplicates', 'messages'}:
            return await ctx.send(view=error('Options: noroles, nocategories, nochannels, nopermissions, duplicates, messages.'))
        await self.confirm_clone(ctx, source_id, target_id, None, selected)

    @clone.command(name='category')
    @commands.is_owner()
    async def clone_category(self, ctx, source_id: int, target_id: int, category_id: int, target_category_id: int = None):
        await self.confirm_clone(ctx, source_id, target_id, category_id, target_category_id=target_category_id)

    async def webhook_access(self, source, target, user_id):
        if (not isinstance(source, discord.TextChannel) or not isinstance(target, discord.TextChannel)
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
        except (discord.HTTPException, asyncio.TimeoutError):
            return False
        return True

    async def copy_webhooks(self, source, target):
        originals, existing = await asyncio.gather(source.webhooks(), target.webhooks())
        names = {hook.name for hook in existing}
        copied = skipped = failed = 0
        for hook in originals:
            if hook.type != discord.WebhookType.incoming or not hook.name or hook.name in names:
                skipped += 1
                continue
            try:
                avatar = hook.avatar
                await target.create_webhook(name=hook.name, avatar=await avatar.read() if avatar else None,
                                            reason='Webhook configuration clone')
            except (discord.DiscordException, asyncio.TimeoutError, OSError, ValueError):
                failed += 1
            else:
                names.add(hook.name)
                copied += 1
        return copied, skipped, failed

    @clone.command(name='webhooks', aliases=['webhook'])
    @commands.is_owner()
    async def clone_webhooks(self, ctx, source_id: int, target_id: int):
        """Copy incoming webhook names and avatars as new webhooks."""
        source, target = self.bot.get_channel(source_id), self.bot.get_channel(target_id)
        access_error = 'Choose two different text channels where you and I can view the channel and manage webhooks.'
        if not await self.webhook_access(source, target, ctx.author.id):
            return await ctx.send(view=error(access_error))
        lock = self.lock_for(target.guild.id)
        started = False

        async def confirm(interaction):
            nonlocal started
            if started or not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            started = True
            await interaction.response.defer(ephemeral=True, thinking=True)
            if lock.locked():
                started = False
                return await interaction.followup.send(view=error('A clone is already running in that server.'), ephemeral=True)
            async with lock:
                if not await self.webhook_access(source, target, interaction.user.id):
                    started = False
                    return await interaction.followup.send(view=error(access_error), ephemeral=True)
                try:
                    copied, skipped, failed = await self.copy_webhooks(source, target)
                except (discord.HTTPException, asyncio.TimeoutError):
                    started = False
                    return await interaction.followup.send(view=error('Could not list the webhooks. Check channel permissions.'), ephemeral=True)
            await interaction.followup.send(view=box(ui.TextDisplay(
                f'### Webhook Clone\n**{copied}** created · **{skipped}** skipped · **{failed}** failed.')), ephemeral=True)
            try:
                await interaction.message.edit(view=None)
            except discord.HTTPException:
                pass

        await send_confirm(ctx, f'Copy incoming webhooks from channel `{source.id}` to channel `{target.id}`? '
                           'New webhooks get new URLs; existing webhooks with matching names are skipped.', 'Copy Webhooks', confirm)

    async def media_access(self, source, target, user_id):
        if not source or not target or source.id == target.id or not getattr(source, 'guild', None) or not getattr(target, 'guild', None):
            return False
        if not hasattr(source, 'history') or not hasattr(target, 'send') or not source.guild.me or not target.guild.me:
            return False
        try:
            actor_source = await source.guild.fetch_member(user_id)
            actor_target = await target.guild.fetch_member(user_id)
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
            try:
                await interaction.response.defer()
                copied, linked, failed, stopped = await self.copy_media(source, target, interaction.user.id, naming[0], stop, naming=naming)
                text = (f'### Media Copy {"Stopped" if stopped else "Finished"}\n**{copied}** uploaded · '
                        f'**{linked}** linked · **{failed}** failed. Repeating the command can post duplicates.')
                await interaction.message.edit(embed=None, view=box(ui.TextDisplay(text)))
            except Exception:
                logging.exception('Media clone stopped')
                await interaction.message.edit(embed=None, view=box(ui.TextDisplay('Media copy stopped. Some files may already have been sent.')))
            finally:
                self.media_stops.pop(target_id, None)
        warning = ' Changing the extension renames files without converting them.' if naming[4] != 'keep' else ''
        await send_confirm(ctx, f'Copy the media history from <#{source_id}> to <#{target_id}>? Existing messages are kept and running it again can post duplicates.' + warning, 'Copy Media', confirm)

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
            try:
                await interaction.response.defer()
                async with self.lock_for(target_id):
                    if not await self.hide_actor(target, interaction.user.id):
                        raise ValueError('Target permissions changed.')
                    counts, problems, _ = await self.copy_structure(source, target)
                    sent, linked, failed, stopped = await self.distribute_videos(source, (first, second), interaction.user.id, stop, naming=naming)
                text = (f'### Paid Setup {"Stopped" if stopped else "Finished"}\n'
                        f'**{counts[0]}** roles · **{counts[1]}** categories · **{counts[2]}** channels created.\n'
                        f'**{sent}** videos uploaded · **{linked}** linked · **{failed}** transfers failed or skipped.\n'
                        f'**{len(problems)}** structure items failed. Repeating can post duplicates.')
                await interaction.message.edit(embed=None, view=box(ui.TextDisplay(text)))
            except Exception:
                logging.exception('Paid clone stopped')
                await interaction.message.edit(embed=None, view=box(ui.TextDisplay('Setup stopped. Some objects or media may already have been copied.')))
            finally:
                self.media_stops.pop(first_id, None)
                self.media_stops.pop(second_id, None)
        warning = ' Changing the extension renames files without converting them.' if naming[4] != 'keep' else ''
        await send_confirm(ctx, f'Copy server structure and distribute source videos between <#{first_id}> and <#{second_id}>? Their existing visibility and permissions determine who can see the videos. Repeating can post duplicates.' + warning, 'Start Setup', confirm)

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
                        if stop.is_set() or not await self.media_access(channel, target, user_id):
                            return sent, linked, failed, True
                        limit = min(25 * 1024 * 1024, target.guild.filesize_limit)
                        if size is not None and size > limit:
                            try:
                                await target.send(url, allowed_mentions=discord.AllowedMentions.none())
                                linked += 1
                            except discord.HTTPException:
                                failed += 1
                            continue
                        try:
                            data = await fetch_public(url, limit=limit)
                            if stop.is_set() or not await self.media_access(channel, target, user_id):
                                return sent, linked, failed, True
                            extension = VIDEO_EXT.search(name).group(0).lower()
                            await target.send(file=discord.File(io.BytesIO(data), filename=media_filename(naming, ordinal - 1, extension)),
                                              allowed_mentions=discord.AllowedMentions.none())
                            sent += 1
                        except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.HTTPException):
                            failed += 1
            except (discord.HTTPException, asyncio.TimeoutError):
                failed += 1
        return sent, linked, failed, False

    @clone.command(name='stop')
    @commands.is_owner()
    async def stop_media(self, ctx, target_id: int):
        event = self.media_stops.get(target_id)
        if not event:
            return await ctx.send(view=error('No media copy is running for that channel.'))
        event.set()
        await ctx.send(view=box(ui.TextDisplay('Stopping the media copy after the current transfer.')))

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
        await send_confirm(ctx, f'Hide **{len(selected)}** selected channels from @everyone? {names}' + (f' and {len(selected)-10} more.' if len(selected) > 10 else '.'), 'Hide Channels', confirm)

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
        await send_confirm(ctx, f'Restore the previous @everyone visibility of up to **{len(rows)}** channels?', 'Restore Visibility', confirm)

    async def copy_media(self, source, target, user_id, prefix, stop, *, video_only=False, naming=None):
        copied = linked = failed = 0
        naming = naming or media_naming(prefix, 'prefix', 2, 1, 'keep')
        limit = min(25 * 1024 * 1024, target.guild.filesize_limit)
        async for message in source.history(limit=None, oldest_first=True):
            if stop.is_set() or not await self.media_access(source, target, user_id):
                return copied, linked, failed, True
            for url, name, size in media_urls(message):
                if video_only and not VIDEO_EXT.search(name):
                    continue
                if stop.is_set() or not await self.media_access(source, target, user_id):
                    return copied, linked, failed, True
                number = copied + linked + failed + 1
                extension = MEDIA_EXT.search(name).group(0).lower()
                if size is not None and size > limit:
                    try:
                        await target.send(url, allowed_mentions=discord.AllowedMentions.none())
                        linked += 1
                    except discord.HTTPException:
                        failed += 1
                    continue
                try:
                    data = await fetch_public(url, limit=limit)
                    if stop.is_set() or not await self.media_access(source, target, user_id):
                        return copied, linked, failed, True
                    await target.send(file=discord.File(io.BytesIO(data), filename=media_filename(naming, number - 1, extension)),
                                      allowed_mentions=discord.AllowedMentions.none())
                    copied += 1
                except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.HTTPException):
                    failed += 1
        return copied, linked, failed, False

    async def confirm_clone(self, ctx, source_id, target_id, category_id, options=frozenset(), *, target_category_id=None):
        source, target = self.bot.get_guild(source_id), self.bot.get_guild(target_id)
        if not source or not target or source_id == target_id:
            return await ctx.send(view=error('Choose two different servers where the bot is present.'))
        if not target.me or not target.me.guild_permissions.manage_channels or not target.me.guild_permissions.manage_roles:
            return await ctx.send(view=error('I need Manage Channels and Manage Roles in the target server.'))
        lock = self.lock_for(target_id)
        if lock.locked():
            return await ctx.send(view=error('A clone is already running in that target server.'))
        started = False
        async def confirm(interaction):
            nonlocal started
            if started or not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('This action is unavailable.', ephemeral=True)
            if lock.locked():
                return await interaction.response.send_message('A clone is already running in that target server.', ephemeral=True)
            started = True
            await interaction.response.defer()
            try:
                async with lock:
                    counts, problems, channels = await self.copy_structure(source, target, category_id, options=options,
                                                                           target_category_id=target_category_id)
                    media_count = media_failed = 0
                    if category_id is not None or 'messages' in options:
                        for source_channel, target_channel in channels:
                            if source_channel.type not in (discord.ChannelType.text, discord.ChannelType.news):
                                continue
                            if target_channel.id in self.media_stops or not await self.media_access(source_channel, target_channel, interaction.user.id):
                                media_failed += 1
                                continue
                            stop = asyncio.Event()
                            self.media_stops[target_channel.id] = stop
                            try:
                                uploaded, linked, failed, stopped = await self.copy_media(source_channel, target_channel,
                                    interaction.user.id, 'liability', stop, video_only=category_id is not None)
                                media_count += uploaded + linked
                                media_failed += failed + int(stopped)
                            finally:
                                self.media_stops.pop(target_channel.id, None)
                text = (f'### Clone Finished\n**{counts[0]}** roles · **{counts[1]}** categories · '
                        f'**{counts[2]}** channels created.\n**{len(problems)}** item(s) could not be copied.')
                if category_id is not None or 'messages' in options:
                    text += f'\n**{media_count}** media files copied or linked · **{media_failed}** failures or stopped transfers.'
                if problems:
                    text += '\n' + '\n'.join(problems[:10])[:2500]
                await interaction.message.edit(embed=None, view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())
            except ValueError as exc:
                await interaction.followup.send(view=error(str(exc)), ephemeral=True)
            except Exception:
                logging.exception('Server clone stopped')
                await interaction.message.edit(embed=None, view=box(ui.TextDisplay('Clone stopped. Some objects may already have been created.')))
        name1, name2 = (discord.utils.escape_markdown(g.name)[:100] for g in (source, target))
        media_note = (' Media will be visible to people with access to the matching target channels; repeating can create duplicates.'
                      if category_id is not None or 'messages' in options else ' No messages are copied by this operation.')
        if 'nopermissions' in options:
            media_note += ' Permissions will not be copied, which can make channels visible to more people.'
        if options:
            media_note += ' Options: ' + ', '.join(sorted(options)) + '.'
        if target_category_id is not None:
            media_note += f' Channels will go into target category `{target_category_id}`.'
        await send_confirm(ctx, f'Copy structure from **{name1}** to **{name2}**? Existing matching roles and channels will be reused.' + media_note, 'Start Clone', confirm)

    async def copy_structure(self, source, target, category_id=None, *, options=frozenset(), target_category_id=None):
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
        for role in sorted(source_roles, key=lambda r: r.position):
            if role.id == source.id:
                continue
            if role.managed:
                issues.append(f'Managed role `{role.name[:80]}` could not be copied.')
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
                    counts[0] += 1
                except (discord.HTTPException, asyncio.TimeoutError):
                    issues.append(f'Could not create role `{role.name[:80]}`.')

        def overwrites(channel):
            if 'nopermissions' in options:
                return {}
            result = {}
            for original, value in channel.overwrites.items():
                is_role = isinstance(original, discord.Role) or getattr(original, 'type', None) is discord.Role
                destination = mapped_roles.get(original.id) if is_role else target.get_member(original.id)
                if destination is None:
                    raise ValueError('A role or member permission overwrite could not be mapped.')
                result[destination] = value
            return result

        category_map = {category_id: destination} if destination is not None else {}
        categories = [] if destination is not None or 'nocategories' in options else sorted((c for c in source_channels if c.type == discord.ChannelType.category), key=lambda c: c.position)
        for category in categories:
            matches = [c for c in target_channels if c.type == discord.ChannelType.category and c.name == category.name]
            if len(matches) == 1:
                category_map[category.id] = matches[0]
                continue
            if matches:
                issues.append(f'Category `{category.name[:80]}` has multiple matches.')
                continue
            try:
                new = await target.create_category(category.name, overwrites=overwrites(category), reason='Server structure clone')
                target_channels.append(new)
                category_map[category.id] = new
                counts[1] += 1
            except (discord.HTTPException, asyncio.TimeoutError, ValueError):
                issues.append(f'Could not safely create category `{category.name[:80]}`.')

        supported = {discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.voice}
        channels = [] if 'nochannels' in options else sorted((c for c in source_channels if c.type != discord.ChannelType.category), key=lambda c: c.position)
        for channel in channels:
            if channel.type not in supported:
                issues.append(f'Unsupported channel type for `{channel.name[:80]}`.')
                continue
            if channel.category_id and channel.category_id not in category_map and 'nocategories' not in options:
                issues.append(f'Could not map the category for `{channel.name[:80]}`.')
                continue
            category = category_map.get(channel.category_id)
            matches = [c for c in target_channels if c.type == channel.type and c.name == channel.name
                       and c.category_id == (category.id if category else None)]
            if len(matches) == 1 and 'duplicates' not in options:
                mapped_channels.append((channel, matches[0]))
                continue
            if len(matches) > 1 and 'duplicates' not in options:
                issues.append(f'Channel `{channel.name[:80]}` has multiple matches.')
                continue
            try:
                kw = {'category': category, 'overwrites': overwrites(channel), 'reason': 'Server structure clone'}
                if channel.type in (discord.ChannelType.text, discord.ChannelType.news):
                    new = await target.create_text_channel(channel.name, topic=channel.topic, nsfw=channel.nsfw,
                        slowmode_delay=channel.slowmode_delay, news=channel.type == discord.ChannelType.news, **kw)
                else:
                    new = await target.create_voice_channel(channel.name, bitrate=min(channel.bitrate, target.bitrate_limit),
                        user_limit=channel.user_limit, nsfw=channel.nsfw, **kw)
                target_channels.append(new)
                mapped_channels.append((channel, new))
                counts[2] += 1
            except (discord.HTTPException, asyncio.TimeoutError, ValueError):
                issues.append(f'Could not safely create channel `{channel.name[:80]}`.')
        return counts, issues, mapped_channels


async def setup(bot):
    await bot.add_cog(Clone(bot))
