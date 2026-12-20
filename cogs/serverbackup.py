"""Server-owner snapshots with private ownership and explicit restoration."""
import asyncio
import json
import re
import secrets
import sqlite3
import time
import weakref

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.banners import banner
from utils.components import AdminPanel, TextModal, button, confirm_view, header, panel, row
from utils.maintenance import schedule_maintenance
from utils.serverbackup import snapshot_server
from utils.serverrestore import RestoreBlocked, validate_snapshot
from utils.ui import box, error, sep, success

MAX_BACKUPS = 15
MAX_BYTES = 64 * 1024 * 1024


class ServerBackupPanel(AdminPanel):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog

    async def allowed(self, interaction):
        if interaction.user.id != self.author_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message('This panel belongs to another user.', ephemeral=True)
            return False
        return True

    async def view(self):
        async def create(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                if not values[0].strip().isdigit():
                    return await i.response.send_message('Enter a whole number of messages.', ephemeral=True)
                await self.run(i, self.cog.create.callback.__get__(self.cog), int(values[0]))
            await interaction.response.send_modal(TextModal('Create Server Backup', [('Messages per channel', '50', False, True, '0–200')], submit))

        async def list_backups(interaction):
            await self.run(interaction, self.cog.list_backups.callback.__get__(self.cog))

        async def manage(interaction):
            if not await self.allowed(interaction):
                return
            async def submit(i, values):
                ident, action = values[0].strip(), values[1].strip().lower()
                choices = {'info': self.cog.info, 'delete': self.cog.delete, 'load': self.cog.load,
                           'restore': self.cog.restore_from_discord}
                if action not in choices:
                    return await i.response.send_message('Choose info, delete, load or restore.', ephemeral=True)
                await self.run(i, choices[action].callback.__get__(self.cog), ident)
            await interaction.response.send_modal(TextModal('Manage Server Backup', [
                ('Backup ID', '', False, True), ('Action', '', False, True, 'info, delete, load or restore')], submit))

        return panel(banner('liability'), header(self.ctx.guild, '> Manage server backups.'), sep(),
                     ui.TextDisplay('### Server Backups\nCreate or inspect backups, get manual restore instructions, or restore after confirmation.'), sep(),
                     row(button('Create', create), button('List', list_backups), button('Manage', manage)))


class ServerBackup(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS server_backups (
            id TEXT PRIMARY KEY, source_guild_id INTEGER NOT NULL, creator_id INTEGER NOT NULL,
            created INTEGER NOT NULL, name TEXT NOT NULL, data TEXT NOT NULL)''')
        await db.conn.commit()

    def lock_for(self, user_id):
        return self.locks.setdefault(user_id, asyncio.Lock())

    async def can_manage(self, ctx):
        return ctx.author.id == ctx.guild.owner_id or await self.bot.is_owner(ctx.author)

    async def owned(self, ctx, backup_id):
        row = await db.fetchone('SELECT source_guild_id,creator_id,created,name,data FROM server_backups WHERE id=?', backup_id.lower())
        if row and (row[1] == ctx.author.id or await self.bot.is_owner(ctx.author)):
            return row
        return None

    @commands.group(name='server', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def server(self, ctx):
        """Manage server snapshots."""
        await ctx.send(view=await ServerBackupPanel(ctx, self).view())

    @server.command(name='create', aliases=['save', 'backup'])
    @commands.guild_only()
    async def create(self, ctx, per_channel: int = 50):
        if not await self.can_manage(ctx):
            return await ctx.send(view=error('Only the server owner or bot owner can create backups.'))
        if not 0 <= per_channel <= 200:
            return await ctx.send(view=error('Choose 0–200 messages per channel.'))
        async with self.lock_for(ctx.author.id):
            if not await self.bot.is_owner(ctx.author):
                row = await db.fetchone('SELECT COUNT(*) FROM server_backups WHERE creator_id=?', ctx.author.id)
                if row[0] >= MAX_BACKUPS:
                    return await ctx.send(view=error('You already have 15 backups. Delete one first.'))
            try:
                async with ctx.typing():
                    data = await snapshot_server(ctx.guild, per_channel)
                    serialized = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
                if len(serialized.encode('utf-8')) > MAX_BYTES:
                    return await ctx.send(view=error('Backup exceeds the size limit; choose fewer messages per channel.'))
            except (discord.DiscordException, asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
                detail = str(exc) if isinstance(exc, ValueError) else 'Discord did not provide the required server data.'
                return await ctx.send(view=error(detail[:500]))
            while True:
                backup_id = secrets.token_hex(4)
                try:
                    await db.execute('INSERT INTO server_backups VALUES (?,?,?,?,?,?)', backup_id, ctx.guild.id, ctx.author.id,
                                     int(time.time()), ctx.guild.name, serialized)
                except sqlite3.IntegrityError:
                    continue
                else:
                    break
        counts = self.counts(data)
        text = f'### Backup Created\nID: `{backup_id}`\n{counts}'
        if data['warnings']:
            text += f'\n**{len(data["warnings"])} warning(s):** ' + '; '.join(data['warnings'][:4])[:800]
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @staticmethod
    def counts(data):
        return (f'**{len(data["roles"])}** roles · **{len(data["channels"])}** channels · '
                f'**{len(data["emojis"])}** emojis · **{len(data["webhooks"])}** webhooks · '
                f'**{sum(len(items) for items in data["messages"].values())}** messages · '
                f'**{len(data["member_roles"])}** members with roles')

    @server.command(name='list', aliases=['ls'])
    @commands.guild_only()
    async def list_backups(self, ctx, scope: str = ''):
        if scope.lower() == 'all' and await self.bot.is_owner(ctx.author):
            rows = await db.fetchall('SELECT id,name,created,creator_id FROM server_backups ORDER BY created DESC LIMIT 25')
        else:
            rows = await db.fetchall('SELECT id,name,created,creator_id FROM server_backups WHERE creator_id=? ORDER BY created DESC LIMIT 25', ctx.author.id)
        lines = [f'`{ident}` **{discord.utils.escape_markdown(name)}** · <t:{created}:R>' for ident, name, created, _ in rows]
        await ctx.send(view=box(ui.TextDisplay('### Server Backups\n' + ('\n'.join(lines)[:3500] or 'No backups.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @server.command(name='info')
    @commands.guild_only()
    async def info(self, ctx, backup_id: str):
        row = await self.owned(ctx, backup_id)
        if not row:
            return await ctx.send(view=error('Backup not found or not yours.'))
        data = json.loads(row[4])
        text = f'### Backup `{backup_id.lower()}`\n**{discord.utils.escape_markdown(row[3])}** · <t:{row[2]}:R>\n{self.counts(data)}'
        if data.get('warnings'):
            text += f'\n**{len(data["warnings"])} warning(s):** ' + '; '.join(data['warnings'][:4])[:800]
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @server.command(name='delete', aliases=['del', 'remove'])
    @commands.guild_only()
    async def delete(self, ctx, backup_id: str):
        async with self.lock_for(ctx.author.id):
            if not await self.owned(ctx, backup_id):
                return await ctx.send(view=error('Backup not found or not yours.'))
            await db.execute('DELETE FROM server_backups WHERE id=?', backup_id.lower())
        await ctx.send(view=success('Backup deleted.'))

    @server.command(name='load')
    @commands.guild_only()
    async def load(self, ctx, backup_id: str):
        """Provide the offline restore command for a backup you own."""
        if not re.fullmatch(r'[0-9a-fA-F]{8}', backup_id) or not await self.can_manage(ctx) or not await self.owned(ctx, backup_id):
            return await ctx.send(view=error('Only the server owner or bot owner can restore an owned backup.'))
        instruction = (f'### Offline Server Restore\nStop **every bot instance** first. On the bot host, in its repository directory, run:\n'
                       f'`python tools/restore_server.py {backup_id.lower()} {ctx.guild.id} --bot-stopped --confirm-wipe`\n'
                       'Current channels, messages, ordinary roles and emojis will be deleted. Webhook IDs will change. '
                       'The tool blocks known bot settings that refer to replaced IDs and saves a safety snapshot (up to 200 messages per channel); it can stop partially if Discord rejects an operation. '
                       'Restart the bot only after the tool exits.')
        try:
            await ctx.author.send(view=box(ui.TextDisplay(instruction)), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not DM the restore instructions.'))
        await ctx.send(view=success('Offline restore instructions sent by DM.'))

    @server.command(name='restore')
    @commands.guild_only()
    @commands.is_owner()
    async def restore_from_discord(self, ctx, backup_id: str):
        """Confirm an offline restore and restart the bot for maintenance."""
        if not await self.bot.is_owner(ctx.author):
            return await ctx.send(view=error('Only the bot owner can restart the bot for a restore.'))
        if not re.fullmatch(r'[0-9a-fA-F]{8}', backup_id):
            return await ctx.send(view=error('Backup not found or not yours.'))
        backup = await self.owned(ctx, backup_id)
        if not backup:
            return await ctx.send(view=error('Backup not found or not yours.'))
        try:
            validate_snapshot(json.loads(backup[4]))
        except (RestoreBlocked, ValueError, TypeError):
            return await ctx.send(view=error('This backup is incomplete or invalid and cannot be restored.'))

        async def confirm(interaction):
            if interaction.guild_id != ctx.guild.id or not await self.owned(ctx, backup_id):
                return await interaction.response.send_message('The backup is no longer available.', ephemeral=True)
            await schedule_maintenance(self.bot, interaction, {
                'kind': 'server', 'backup': backup_id.lower(), 'guild_id': ctx.guild.id, 'user_id': interaction.user.id,
            })

        await ctx.send(view=confirm_view(ctx,
            'Restore this backup? Current channels, messages, ordinary roles and emojis will be deleted. '
            'The bot will stop and restart; another running instance blocks the restore. '
            'A safety snapshot is saved, but Discord errors can leave a partial restore.',
            'Confirm Restore', confirm))


async def setup(bot):
    await bot.add_cog(ServerBackup(bot))
