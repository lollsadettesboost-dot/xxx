"""Restore a saved server backup while every bot instance is stopped."""
import argparse
import asyncio
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import discord
from dotenv import load_dotenv

from utils import db
from utils.serverrestore import RestoreBlocked, restore, validate_snapshot


def read_backup(backup_id):
    import json
    others = db._other_bot_databases()
    if len(others) > 1 or (others and Path(db.DEFAULT_DB_PATH).exists()):
        raise RestoreBlocked('Multiple bot databases exist; reconcile them first.')
    database = others[0] if others else Path(db.DEFAULT_DB_PATH)
    if not database.is_file():
        raise RestoreBlocked('The bot database was not found.')
    if backup_id.startswith('data/restore-safety/'):
        path = Path(backup_id).resolve(strict=True)
        if path.parent != Path('data/restore-safety').resolve() or not path.name.startswith('server-') or path.suffix != '.json':
            raise RestoreBlocked('Safety snapshot must be a file in data/restore-safety/.')
        if path.stat().st_size > 64 * 1024 * 1024:
            raise RestoreBlocked('Safety snapshot is larger than the supported limit.')
        with path.open(encoding='utf-8') as file:
            data = json.load(file)
        validate_snapshot(data)
        return str(database), data
    if not re.fullmatch(r'[0-9a-fA-F]{8}', backup_id):
        raise RestoreBlocked('Use an eight-character backup ID or a safety snapshot path.')
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        row = conn.execute('SELECT data FROM server_backups WHERE id=?', (backup_id.lower(),)).fetchone()
    if not row:
        raise RestoreBlocked('Backup not found.')
    if len(row[0].encode('utf-8')) > 64 * 1024 * 1024:
        raise RestoreBlocked('Backup is larger than the supported limit.')
    data = json.loads(row[0])
    validate_snapshot(data)
    return str(database), data


async def run_restore(token, guild_id, database, data):
    intents = discord.Intents.default()
    intents.members = True
    client = discord.Client(intents=intents)
    result = {'error': None, 'started': False}

    @client.event
    async def on_ready():
        if result['started']:
            return
        result['started'] = True
        try:
            guild = client.get_guild(guild_id)
            if not guild:
                raise RestoreBlocked('The bot is not connected to the requested server.')
            path = await restore(guild, database, data)
            print(f'Restore completed. Safety snapshot: {path}', flush=True)
        except Exception as exc:
            result['error'] = exc
        finally:
            await client.close()

    await client.start(token)
    if result['error']:
        raise result['error']
    if not result['started']:
        raise RestoreBlocked('The bot did not become ready.')


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup_id')
    parser.add_argument('guild_id', type=int)
    parser.add_argument('--bot-stopped', action='store_true', help='confirm every bot instance is stopped')
    parser.add_argument('--confirm-wipe', action='store_true', help='confirm current channels, roles and emojis will be deleted')
    args = parser.parse_args()
    if not args.bot_stopped or not args.confirm_wipe:
        parser.error('stop every bot instance; pass --bot-stopped --confirm-wipe to replace current channels, roles and emojis')
    load_dotenv()
    token = next(((os.getenv(key) or '').strip().strip("\"'") for key in ('TOKEN', 'DISCORD_TOKEN', 'BOT_TOKEN')
                  if (os.getenv(key) or '').strip().strip("\"'")), '')
    if not token:
        parser.error('configure the bot TOKEN in this environment')
    try:
        lock = db.acquire_use_lock(exclusive=True)
    except BlockingIOError:
        parser.error('the bot database is in use; stop every bot instance first')
    try:
        database, data = read_backup(args.backup_id)
        asyncio.run(run_restore(token, args.guild_id, database, data))
    except (RestoreBlocked, sqlite3.Error, OSError, ValueError, discord.DiscordException) as exc:
        print(f'Restore blocked: {exc}', file=sys.stderr)
        return 1
    finally:
        os.close(lock)
    return 0


if __name__ == '__main__':
    sys.exit(main())
