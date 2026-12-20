"""Find bot configuration references that a destructive server restore would invalidate."""
import re
import json
from pathlib import Path

import aiosqlite

SNOWFLAKE = re.compile(r'(?<!\d)\d{15,22}(?!\d)')
IGNORED = {'server_backups', 'sqlite_sequence'}


def quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def referenced_files(data_dir, guild_id, ids):
    """Inspect the bot's non-database JSON state without exposing its contents."""
    identifiers = {int(value) for value in ids} | {guild_id}
    found = set()
    def contains(value):
        if isinstance(value, int) and not isinstance(value, bool):
            return value in identifiers
        if isinstance(value, str):
            return ((value.isdigit() and int(value) in identifiers) or
                    any(int(match.group()) in identifiers for match in SNOWFLAKE.finditer(value)))
        if isinstance(value, list):
            return any(contains(item) for item in value)
        if isinstance(value, dict):
            return any(contains(key) or contains(item) for key, item in value.items())
        return False
    for name in ('emojis.json', 'help-image.json', 'restart.json'):
        path = Path(data_dir) / name
        if not path.exists():
            continue
        if path.stat().st_size > 10_000_000:
            raise ValueError(f'Cannot safely inspect {name}: file is too large.')
        with path.open(encoding='utf-8') as file:
            if contains(json.load(file)):
                found.add(name)
    return found


async def referenced_tables(database, guild_id, ids):
    """Conservatively flag persisted references to channels, roles, emojis or messages."""
    ids = {int(value) for value in ids if int(value) != guild_id}
    text_ids = ids | {guild_id}
    found = set()
    async with aiosqlite.connect(database) as conn:
        await conn.execute('PRAGMA query_only=ON')
        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cursor:
            tables = [row[0] for row in await cursor.fetchall() if row[0] not in IGNORED and not row[0].startswith('sqlite_')]
        for table in tables:
            identifier = quote_identifier(table)
            async with conn.execute(f'PRAGMA table_info({identifier})') as cursor:
                columns = [row[1] for row in await cursor.fetchall()]
            if not columns:
                continue
            # Credentials are unrelated to channel/role mappings and must not be inspected.
            indices = [index for index, name in enumerate(columns) if not any(s in name.lower() for s in ('token', 'secret', 'password'))]
            if not indices:
                continue
            statement = 'SELECT ' + ','.join(quote_identifier(columns[i]) for i in indices) + f' FROM {identifier}'
            names = [columns[i].lower() for i in indices]
            async with conn.execute(statement) as cursor:
                async for row in cursor:
                    values = dict(zip(names, row))
                    if any(values.get(key) == guild_id or values.get(key) == str(guild_id) for key in ('source_id', 'target_id', 'source_guild_id', 'target_guild_id')):
                        found.add(table)
                        break
                    if values.get('guild_id') in (guild_id, str(guild_id)):
                        if any((name.endswith('message_id') or name.endswith('msg_id')) and value not in (None, 0, '') for name, value in values.items()):
                            found.add(table)
                            break
                    hit = False
                    for name, value in values.items():
                        if name == 'guild_id':
                            continue
                        if isinstance(value, int) and value in ids:
                            hit = True
                            break
                        if isinstance(value, str):
                            if len(value) <= 22 and value.isdigit() and int(value) in text_ids:
                                hit = True
                                break
                            if any(int(match.group()) in text_ids for match in SNOWFLAKE.finditer(value)):
                                hit = True
                                break
                    if hit:
                        found.add(table)
                        break
    return found
