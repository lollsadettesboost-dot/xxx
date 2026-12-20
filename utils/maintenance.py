"""Schedule confirmed offline maintenance and report its result privately."""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import discord

from utils.dbrestore import pending_path
from utils.import_errors import IMPORT_FAILURE_CODES

IMPORT_FAILURE_MESSAGES = {
    'export_unavailable': 'The staged export is missing or unreadable. Attach the backup to `db read` again.',
    'invalid_export': 'The staged export is invalid. Use the JSON or JSON.gz backup produced by the old bot.',
    'unsupported': 'The export has unsupported data. Review the preview and confirm a partial import if appropriate.',
    'database_busy': 'The database is in use. Stop any other bot instances using it, then try again.',
    'database_unavailable': 'The bot database could not be opened or identified. Check the Railway storage and bot logs.',
    'database_schema': 'The bot database schema is incompatible with this import. Update the bot and check its logs.',
    'safety_backup': 'The safety backup could not be created. Check available storage and permissions.',
    'write_failed': 'The database rejected the import. Check the bot logs and safety backup before retrying.',
    'internal': 'The import encountered an unexpected error. Check the bot logs.',
    'process_unavailable': 'The import process could not be started. Check the bot logs.',
}


def maintenance_command(request):
    kind, user_id = request.get('kind'), request.get('user_id')
    if type(user_id) is not int or user_id <= 0:
        raise ValueError('Invalid maintenance requester.')
    if kind == 'server':
        backup, guild_id = request.get('backup'), request.get('guild_id')
        if not isinstance(backup, str) or not re.fullmatch(r'[0-9a-f]{8}', backup) or type(guild_id) is not int or guild_id <= 0:
            raise ValueError('Invalid server restore request.')
        return [sys.executable, 'tools/restore_server.py', backup, str(guild_id), '--bot-stopped', '--confirm-wipe']
    if kind == 'database':
        path = pending_path(request.get('backup', ''))
        if path.parent != Path('data/restore-pending').resolve():
            raise ValueError('Only privately staged backups can be restored from Discord.')
        return [sys.executable, 'tools/restore_database.py', str(path), '--bot-stopped', '--confirm-replace']
    if kind == 'legacy':
        raw = request.get('backup', '')
        if not isinstance(raw, str):
            raise ValueError('Invalid legacy backup.')
        path = Path(raw).resolve(strict=True)
        if (path.parent != Path('data/legacy-pending').resolve() or not path.is_file() or
                path.suffix.lower() not in ('.json', '.gz') or type(request.get('partial')) is not bool or
                type(request.get('overwrite', False)) is not bool):
            raise ValueError('Only staged legacy exports can be imported from Discord.')
        command = [sys.executable, 'tools/import_legacy.py', str(path), '--apply', '--bot-stopped', '--diagnostic-exit-codes']
        if request['partial']:
            command.append('--allow-partial')
        if request.get('overwrite', False):
            command.append('--overwrite')
        return command
    raise ValueError('Unknown maintenance request.')


def execute_maintenance(request):
    """Called only after the running bot has closed its DB and gateway."""
    failure = None
    try:
        command = maintenance_command(request)
    except FileNotFoundError:
        failure = 'export_unavailable' if request.get('kind') == 'legacy' else None
        succeeded = False
    except (OSError, ValueError):
        succeeded = False
    else:
        try:
            result = subprocess.run(command, check=False)
            succeeded = result.returncode == 0
            if not succeeded and request.get('kind') == 'legacy':
                failure = next((name for name, code in IMPORT_FAILURE_CODES.items() if code == result.returncode), None)
        except OSError:
            succeeded = False
            failure = 'process_unavailable' if request.get('kind') == 'legacy' else None
    directory = Path('data')
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'.maintenance-result-{request["user_id"]}.json'
    fd, tmp = tempfile.mkstemp(prefix='.maintenance-result-', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump({'user_id': request['user_id'], 'kind': request['kind'], 'succeeded': succeeded, 'failure': failure,
                       'partial': request['kind'] == 'legacy' and request.get('partial', False)}, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return succeeded


async def schedule_maintenance(bot, interaction, request, *, deferred=False):
    """Accept a confirmed owner request once, then close the bot for maintenance."""
    async def reply(message):
        if deferred:
            return await interaction.followup.send(message, ephemeral=True)
        return await interaction.response.send_message(message, ephemeral=True)
    if not await bot.is_owner(interaction.user):
        return await reply('Only the bot owner can schedule maintenance.')
    if getattr(bot, 'maintenance_request', None):
        return await reply('Maintenance is already scheduled.')
    try:
        maintenance_command(request)
    except (ValueError, OSError):
        return await reply('The staged backup is no longer available.')
    bot.maintenance_request = request
    try:
        await reply('The bot will restart for maintenance. The result will be sent to you by DM.')
    except BaseException:
        bot.maintenance_request = None
        raise
    asyncio.create_task(bot.close())


async def deliver_results(bot):
    """Deliver only the result associated with the requesting bot owner."""
    for path in Path('data').glob('.maintenance-result-*.json'):
        try:
            info = json.loads(path.read_text(encoding='utf-8'))
            user_id = info['user_id']
            if type(user_id) is not int or path.name != f'.maintenance-result-{user_id}.json' or info['kind'] not in ('server', 'database', 'legacy'):
                continue
            user = bot.get_user(user_id) or await bot.fetch_user(user_id)
            if not await bot.is_owner(user):
                continue
            action = 'Import' if info['kind'] == 'legacy' else 'Restore'
            complete = ('Partial import completed. Unsupported categories remain in the original export. A safety backup was saved.'
                        if info['kind'] == 'legacy' and info.get('partial') else
                        f'{action} completed. A safety backup was saved.')
            if info['succeeded']:
                text = complete
            elif info['kind'] == 'legacy':
                text = 'Import failed. ' + IMPORT_FAILURE_MESSAGES.get(info.get('failure'), 'Check the bot logs for the cause.')
            else:
                text = 'Restore failed. Check the bot logs.' + (' The server may be partially restored.' if info['kind'] == 'server' else '')
            await user.send(text, allowed_mentions=discord.AllowedMentions.none())
            path.unlink()
        except (OSError, ValueError, KeyError, TypeError, discord.HTTPException, asyncio.TimeoutError):
            continue
