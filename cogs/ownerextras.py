"""Owner-only shortcuts that respect the existing developer controls."""
import asyncio
import io
import logging
import os
import secrets
import sqlite3
import time
import zipfile
from pathlib import Path
from contextlib import closing

import aiosqlite
import discord
import psycopg
from discord import ui
from discord.ext import commands
from cogs.devpanel import DevPanel, EXEC_ON
from cogs.devpanel import backup_zip
from utils import db, postgres_restore
from utils.components import confirm_view
from utils.dbrestore import MAX_ARCHIVE, current_database, extract_checked, pending_path
from utils.maintenance import schedule_maintenance
from utils.ticketlocks import ticket_counter_lock
from utils.ui import box, error, success
from tools.import_legacy import LegacySchemaError, build_plan, preview, read_export


class OwnerExtras(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.group(name='db', invoke_without_command=True, case_insensitive=True, hidden=True)
    @commands.is_owner()
    async def database(self, ctx):
        """Send a consistent database backup privately to the bot owner."""
        await self.send_database_backup(ctx)

    async def send_database_backup(self, ctx):
        buf, count = await asyncio.to_thread(backup_zip)
        try:
            await ctx.author.send(file=discord.File(buf, filename=f'backup-{int(time.time())}.zip'))
        except discord.HTTPException:
            return await ctx.send(view=error('Could not send the backup by DM.'))
        await ctx.send(view=success(f'Sent **{count}** database(s) by DM.'))

    @database.command(name='export', aliases=['dump'])
    @commands.is_owner()
    async def database_export(self, ctx):
        """Send the database backup privately."""
        await self.send_database_backup(ctx)

    @database.command(name='read', aliases=['import'])
    @commands.is_owner()
    async def database_read(self, ctx):
        """Restore source JSON to PostgreSQL or stage a current SQLite ZIP."""
        attachment = await self.database_attachment(ctx)
        if attachment and attachment.filename.lower().endswith('.zip'):
            return await self.database_read_sqlite.callback(self, ctx)
        if not attachment or not attachment.filename.lower().endswith(('.json', '.json.gz')):
            return await ctx.send(view=error('Attach or reply to a source JSON or JSON.gz database backup.'))
        if not 0 < attachment.size <= MAX_ARCHIVE:
            return await ctx.send(view=error('Choose a database backup up to 24 MB.'))
        try:
            url = postgres_restore.database_url()
            payload = await attachment.read()
            entries = await asyncio.to_thread(postgres_restore.parse_backup, payload,
                                              compressed=attachment.filename.lower().endswith('.gz'))
        except postgres_restore.BackupError as exc:
            return await ctx.send(view=error(str(exc)))
        except (discord.HTTPException, asyncio.TimeoutError):
            return await ctx.send(view=error('Could not download the database backup.'))

        used = False
        async def confirm(interaction):
            nonlocal used
            if used:
                return await interaction.response.send_message('This restore was already used. Run `db read` again.', ephemeral=True)
            used = True
            if not await self.bot.is_owner(interaction.user):
                used = False
                return await interaction.response.send_message('Only the bot owner can restore data.', ephemeral=True)
            await interaction.response.defer(ephemeral=True, thinking=True)

            async def send_backup(data, filename):
                await interaction.user.send(file=discord.File(io.BytesIO(data), filename=filename),
                                            allowed_mentions=discord.AllowedMentions.none())

            try:
                result = await postgres_restore.restore(url, entries, send_backup)
            except postgres_restore.CommitUncertain:
                return await interaction.followup.send('PostgreSQL did not confirm the restore result. Check the database before retrying.', ephemeral=True)
            except postgres_restore.BackupError as exc:
                return await interaction.followup.send(str(exc), ephemeral=True)
            except postgres_restore.BackupDeliveryError:
                return await interaction.followup.send('Could not send the safety backup by DM. No restore was committed.', ephemeral=True)
            except psycopg.errors.UndefinedTable:
                return await interaction.followup.send('The PostgreSQL database has no `bot_kv` table. Check `DATABASE_URL`.', ephemeral=True)
            except (psycopg.errors.UndefinedColumn, psycopg.errors.InvalidColumnReference):
                return await interaction.followup.send('The PostgreSQL `bot_kv` table has an incompatible schema.', ephemeral=True)
            except psycopg.errors.LockNotAvailable:
                return await interaction.followup.send('PostgreSQL is busy. Stop other bots using this database and try again.', ephemeral=True)
            except (psycopg.Error, OSError) as exc:
                logging.error('PostgreSQL restore failed: %s', type(exc).__name__)
                return await interaction.followup.send('PostgreSQL restore failed. Check the connection, permissions and bot logs.', ephemeral=True)
            self.bot.restart_requested = True
            try:
                extra = (' An incompatible `bot_kv` was preserved; its existing rows were not imported.'
                         if result.separate else '')
                await interaction.followup.send(f'Restored **{result.count}** PostgreSQL keys. A backup of the destination table was sent by DM.'
                                                f'{extra} The bot will restart and apply supported settings; check logs for unsupported data.', ephemeral=True)
            finally:
                await self.bot.close()

        await ctx.send(view=confirm_view(ctx,
            f'Restore **{len(entries)}** keys to PostgreSQL? Matching keys will be overwritten. '
            'A backup of the destination table will be sent by DM first. Stop other bots writing to this database while restoring. '
            'A missing table will be created. An incompatible `bot_kv` will be preserved and a separate table used; its existing rows will not be copied. '
            'The bot will restart and apply supported settings to SQLite. Unsupported source data stays in PostgreSQL.',
            'Confirm Restore', confirm, on_cancel_text='Restore cancelled.', timeout=300))

    async def database_attachment(self, ctx):
        attachments = ctx.message.attachments
        reference = ctx.message.reference
        if not attachments and reference:
            original = reference.resolved
            if original is None and reference.message_id:
                try:
                    original = await ctx.channel.fetch_message(reference.message_id)
                except (discord.HTTPException, asyncio.TimeoutError):
                    original = None
            attachments = getattr(original, 'attachments', [])
        return attachments[0] if attachments else None

    @database.command(name='readsqlite', aliases=['importsqlite'])
    @commands.is_owner()
    async def database_read_sqlite(self, ctx):
        """Stage a source JSON export or current SQLite ZIP for offline import."""
        attachment = await self.database_attachment(ctx)
        if not attachment:
            return await ctx.send(view=error('Attach or reply to a source JSON/JSON.gz export or a current database ZIP.'))
        if attachment.filename.lower().endswith(('.json', '.json.gz')):
            return await self.stage_legacy(ctx, attachment, confirm_restore=True)
        if not attachment.filename.lower().endswith('.zip') or not 0 < attachment.size <= MAX_ARCHIVE:
            return await ctx.send(view=error('Choose a database backup ZIP up to 24 MB.'))
        try:
            payload = await attachment.read()
        except (discord.HTTPException, asyncio.TimeoutError):
            return await ctx.send(view=error('Could not download the backup.'))
        if len(payload) > MAX_ARCHIVE:
            return await ctx.send(view=error('The backup is too large.'))
        directory = Path('data/restore-pending')
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / f'database-{secrets.token_hex(12)}.zip'
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            def validate():
                candidate = extract_checked(path, current_database())
                candidate.unlink()
            await asyncio.to_thread(validate)
            text = (f'### Offline Database Restore\nStop **every bot instance**, then on the bot host run:\n'
                    f'`python tools/restore_database.py {path} --bot-stopped --confirm-replace`\n'
                    f'Or use `db restore {path}` to confirm and restart the bot for maintenance.\n'
                    'The database will be replaced with the staged backup. A safety copy is saved first. '
                    'Restart the bot after the tool exits, then delete the staged ZIP when it is no longer needed.')
            await ctx.author.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())
        except asyncio.CancelledError:
            path.unlink(missing_ok=True)
            raise
        except (ValueError, OSError, sqlite3.Error, zipfile.BadZipFile, discord.HTTPException):
            path.unlink(missing_ok=True)
            return await ctx.send(view=error('Could not validate or privately stage this backup. Its database schema must match the current bot.'))
        await ctx.send(view=success('Backup staged privately. Offline restore instructions were sent by DM.'))

    async def stage_legacy(self, ctx, attachment, *, confirm_restore=False):
        """Privately stage and inspect a JavaScript bot database export."""
        if not 0 < attachment.size <= MAX_ARCHIVE:
            return await ctx.send(view=error('Choose a JSON export up to 24 MB.'))
        try:
            payload = await attachment.read()
        except (discord.HTTPException, asyncio.TimeoutError):
            return await ctx.send(view=error('Could not download the export.'))
        if len(payload) > MAX_ARCHIVE:
            return await ctx.send(view=error('The export is too large.'))
        directory = Path('data/legacy-pending')
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        suffix = '.json.gz' if attachment.filename.lower().endswith('.gz') else '.json'
        path = directory / f'legacy-{secrets.token_hex(12)}{suffix}'
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            def inspect():
                plan, unsupported = build_plan(read_export(path), overwrite=confirm_restore)
                target = current_database()
                with closing(sqlite3.connect(target.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
                    supported = preview(connection, plan)
                return plan, supported, unsupported
            plan, supported, unsupported = await asyncio.to_thread(inspect)
            safe = lambda value: discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)))
            ready = ', '.join(f'{safe(name)}: {count}' for name, count in supported.items()) or 'None'
            pending = ', '.join(f'{safe(name)}: {count}' for name, count in unsupported.items()) or 'None'
            command = f'db importlegacy {path}' + (' partial' if unsupported else '')
            instructions = ('Use the confirmation button in the original channel to overwrite matching supported data. '
                            if confirm_restore else f'Use `{command}` to review and confirm. Existing records are preserved. ')
            text = (f'### Legacy Import Preview\n**Supported operations:** {ready[:1100]}\n**Needs review:** {pending[:1500]}\n'
                    f'{instructions}Unsupported data remains in the original export.')
            await ctx.author.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())
        except asyncio.CancelledError:
            path.unlink(missing_ok=True)
            raise
        except LegacySchemaError:
            path.unlink(missing_ok=True)
            return await ctx.send(view=error('The current bot database is missing tables or columns needed for this import. Check the bot version and logs.'))
        except (ValueError, OSError, sqlite3.Error, discord.HTTPException):
            path.unlink(missing_ok=True)
            return await ctx.send(view=error('Could not inspect this export or send the private preview.'))
        if not confirm_restore:
            return await ctx.send(view=success('Legacy export staged; the preview was sent by DM.'))
        if not plan:
            return await ctx.send(view=error('No supported records were found. Check the private preview.'))

        busy = False
        async def confirm(interaction):
            nonlocal busy
            if busy or getattr(self.bot, 'maintenance_request', None):
                return await interaction.response.send_message('Maintenance is already scheduled.', ephemeral=True)
            if not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('Only the bot owner can restore data.', ephemeral=True)
            busy = True
            try:
                await interaction.response.defer(ephemeral=True, thinking=True)
                try:
                    snapshot, count = await asyncio.to_thread(backup_zip)
                    if not count:
                        raise ValueError('No database found for the safety backup.')
                    await interaction.user.send(file=discord.File(snapshot, filename=f'pre-restore-{int(time.time())}.zip'))
                except (ValueError, OSError, sqlite3.Error, discord.HTTPException):
                    return await interaction.followup.send('Could not send a safety backup by DM. Restore cancelled.', ephemeral=True)
                await schedule_maintenance(self.bot, interaction, {
                    'kind': 'legacy', 'backup': str(path), 'partial': bool(unsupported),
                    'overwrite': True, 'user_id': interaction.user.id,
                }, deferred=True)
            finally:
                if not getattr(self.bot, 'maintenance_request', None):
                    busy = False

        warning = (f'**{len(unsupported)}** unsupported categories will not be imported; see the private preview. '
                   if unsupported else '')
        await ctx.send(view=confirm_view(ctx,
            f'Restore supported data from this export? Matching current records will be overwritten. {warning}'
            'A safety backup will be sent by DM first, and the bot will restart.',
            'Confirm Partial Import' if unsupported else 'Confirm Restore', confirm,
            on_cancel_text='Restore cancelled.', timeout=300))

    @database.command(name='legacy')
    @commands.is_owner()
    async def database_legacy(self, ctx):
        """Preview a JavaScript bot JSON export without changing current data."""
        attachments = ctx.message.attachments
        if not attachments:
            return await ctx.send(view=error('Attach the JavaScript bot JSON export.'))
        attachment = attachments[0]
        if not attachment.filename.lower().endswith(('.json', '.json.gz')):
            return await ctx.send(view=error('Choose a JSON or JSON.gz export.'))
        await self.stage_legacy(ctx, attachment)

    @database.command(name='importlegacy')
    @commands.is_owner()
    async def database_import_legacy(self, ctx, path: str, mode: str = ''):
        """Confirm a staged legacy import and restart for offline maintenance."""
        try:
            staged = Path(path).resolve(strict=True)
            if staged.parent != Path('data/legacy-pending').resolve() or not staged.is_file() or staged.suffix.lower() not in ('.json', '.gz'):
                raise ValueError('Export was not staged by the bot.')
            if mode.lower() not in ('', 'partial'):
                raise ValueError('Choose full import or partial.')
            plan, unsupported = await asyncio.to_thread(lambda: build_plan(read_export(staged)))
            if unsupported and mode.lower() != 'partial':
                return await ctx.send(view=error('This export has unsupported data. Inspect the private preview and specify `partial` only if you accept that limitation.'))
        except (ValueError, OSError):
            return await ctx.send(view=error('Choose a valid staged legacy export.'))

        async def confirm(interaction):
            await schedule_maintenance(self.bot, interaction, {
                'kind': 'legacy', 'backup': str(staged), 'partial': mode.lower() == 'partial', 'user_id': interaction.user.id,
            })

        warning = (f'**{len(unsupported)}** unsupported categories will remain in the original export. '
                   if unsupported else '')
        await ctx.send(view=confirm_view(ctx,
            f'Import up to **{len(plan)}** supported records? Existing records stay unchanged. {warning}'
            'The bot will stop and restart; a safety backup is saved first.', 'Confirm Import', confirm))

    @database.command(name='restore')
    @commands.is_owner()
    async def database_restore(self, ctx, path: str):
        """Confirm a staged database restore and restart for offline maintenance."""
        try:
            staged = pending_path(path)
            if staged.parent != Path('data/restore-pending').resolve():
                raise ValueError('Backup was not staged by the bot.')
            candidate = await asyncio.to_thread(extract_checked, staged, current_database())
            candidate.unlink()
        except (ValueError, OSError, sqlite3.Error, zipfile.BadZipFile):
            return await ctx.send(view=error('Choose a valid staged backup with a matching database schema.'))

        async def confirm(interaction):
            await schedule_maintenance(self.bot, interaction, {
                'kind': 'database', 'backup': str(staged), 'user_id': interaction.user.id,
            })

        await ctx.send(view=confirm_view(ctx,
            'Replace the current bot database with this backup? The bot will stop and restart. '
            'A safety backup is saved first; another running instance blocks the restore.',
            'Confirm Restore', confirm))

    @database.command(name='tickets')
    @commands.is_owner()
    @commands.guild_only()
    async def database_tickets(self, ctx, last: int = None):
        """View or set the last assigned ticket number for this server."""
        if last is not None and not 0 <= last <= 9_999_999:
            return await ctx.send(view=error('Choose a number from 0 to 9,999,999.'))
        async with ticket_counter_lock(self.bot, ctx.guild.id):
            async with aiosqlite.connect(db.DB_PATH) as conn:
                await db.configure_connection(conn)
                await conn.execute('BEGIN IMMEDIATE')
                try:
                    async with conn.execute('SELECT counter FROM ticket_config WHERE guild_id=?', (ctx.guild.id,)) as cur:
                        old = await cur.fetchone()
                    async with conn.execute('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', (ctx.guild.id,)) as cur:
                        advanced = await cur.fetchone()
                    current = max(old[0] if old else 0, advanced[0] if advanced else 0)
                    if last is not None:
                        await conn.execute('UPDATE ticket_config SET counter=? WHERE guild_id=?', (last, ctx.guild.id))
                        await conn.execute('INSERT INTO ticket_panel_settings (guild_id,counter) VALUES (?,?) '
                                           'ON CONFLICT(guild_id) DO UPDATE SET counter=excluded.counter', (ctx.guild.id, last))
                        current = last
                    await conn.commit()
                except BaseException:
                    await conn.rollback()
                    raise
        await ctx.send(view=box(ui.TextDisplay(f'### Ticket Counter\nLast: **#{current:04d}**\nNext: **#{current + 1:04d}**')))

    @commands.command(name='eval', hidden=True)
    @commands.is_owner()
    async def eval_command(self, ctx, *, code: str):
        """Run Python using the existing developer execution controls."""
        if not EXEC_ON:
            return await ctx.send(view=error('Developer execution is disabled.'))
        dev = self.bot.get_cog('DevPanel')
        if not dev:
            return await ctx.send(view=error('Developer tools are unavailable.'))
        await DevPanel.dev_py.callback(dev, ctx, code=code)

    @commands.command(name='exec', hidden=True)
    @commands.is_owner()
    async def exec_command(self, ctx, *, command: str = ''):
        """The source's shell shortcut is disabled."""
        await ctx.send(view=error('This shell shortcut is disabled.'))

    @commands.command(name='leaveguild', hidden=True)
    @commands.guild_only()
    @commands.is_owner()
    async def leaveguild(self, ctx, target: str = 'server'):
        """Leave the current server after the bot owner confirms."""
        if target.lower() != 'server':
            return await ctx.send(view=error('Use `leave server`.'))
        async def confirm(interaction):
            if interaction.guild_id != ctx.guild.id or not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('Only the bot owner can do that.', ephemeral=True)
            await interaction.response.send_message('Leaving the server.', ephemeral=True)
            await ctx.guild.leave()
        await ctx.send(view=confirm_view(ctx, 'Leave this server?', 'Leave Server', confirm))

    @commands.command(name='servers', hidden=True)
    @commands.guild_only()
    @commands.is_owner()
    async def servers(self, ctx):
        """Send the bot owner a private server list with available invites."""
        try:
            await ctx.author.send('Collecting the bot’s server list and available invites.')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send you a DM.'))
        lines = []
        for guild in sorted(self.bot.guilds, key=lambda item: item.member_count or 0, reverse=True):
            invitation = None
            try:
                invitations = await guild.invites()
                invitation = next((item for item in invitations if item.channel), None)
            except discord.HTTPException:
                pass
            if not invitation and guild.me:
                channel = next((item for item in guild.text_channels
                                if item.permissions_for(guild.me).view_channel
                                and item.permissions_for(guild.me).create_instant_invite), None)
                if channel:
                    try:
                        invitation = await channel.create_invite(max_age=604800, max_uses=0, unique=False,
                                                                 reason='Bot owner requested a server list')
                    except discord.HTTPException:
                        pass
            name = discord.utils.escape_markdown(guild.name)[:100]
            lines.append(f'**{name}** (`{guild.id}`) · {guild.member_count or 0} members\n'
                         + (f'{invitation.url}' if invitation else 'No invite available.'))
        chunks, current = [], '### Servers\n'
        for line in lines:
            if len(current) + len(line) + 2 > 3000:
                chunks.append(current)
                current = ''
            current += line + '\n\n'
        chunks.append(current if lines else current + 'None.')
        try:
            for chunk in chunks:
                await ctx.author.send(view=box(ui.TextDisplay(chunk)), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not finish sending the server list by DM.'))
        await ctx.send(view=success('Server list sent by DM.'))


async def setup(bot):
    await bot.add_cog(OwnerExtras(bot))
