"""Restore the source bot's serialized PostgreSQL keys without converting them."""
import asyncio
import datetime
import gzip
import io
import json
import logging
import os
import zlib
from urllib.parse import urlsplit

import psycopg

from utils.dbrestore import MAX_ARCHIVE

MAX_JSON = 64 * 1024 * 1024
GZIP_THRESHOLD = 8 * 1024 * 1024
SEND_TIMEOUT = 60


class BackupError(ValueError):
    """The source backup or safety snapshot cannot be used."""


class CommitUncertain(Exception):
    """The connection was lost while PostgreSQL was confirming the commit."""


class BackupDeliveryError(Exception):
    """The safety snapshot could not be confirmed as delivered."""


def database_url():
    """Read Railway's PostgreSQL URL without exposing its credentials."""
    value = (os.getenv('DATABASE_URL') or '').strip()
    try:
        parts = urlsplit(value)
        if parts.scheme not in ('postgres', 'postgresql') or not parts.hostname:
            raise ValueError
    except ValueError as exc:
        raise BackupError('A valid PostgreSQL DATABASE_URL is required.') from exc
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BackupError('The backup contains duplicate JSON keys.')
        result[key] = value
    return result


def parse_backup(payload, *, compressed=False):
    """Read the source db export while preserving each stored value exactly."""
    if not payload or len(payload) > MAX_ARCHIVE:
        raise BackupError('Choose a JSON or JSON.gz backup up to 24 MB.')
    try:
        if compressed:
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as source:
                raw = source.read(MAX_JSON + 1)
        else:
            raw = payload
        if len(raw) > MAX_JSON:
            raise BackupError('The expanded backup exceeds 64 MB.')
        document = json.loads(raw, object_pairs_hook=_unique_object)
    except (OSError, EOFError, UnicodeError, json.JSONDecodeError, zlib.error, RecursionError) as exc:
        raise BackupError('The backup is not valid JSON or gzip.') from exc
    if not isinstance(document, dict) or not isinstance(document.get('data'), dict):
        raise BackupError('The file is not a source bot database export.')
    entries = document['data']
    try:
        if any(not isinstance(key, str) or not isinstance(value, str) or '\x00' in key or '\x00' in value
               for key, value in entries.items()):
            raise BackupError('The backup must contain serialized text keys and values.')
        for key, value in entries.items():
            key.encode('utf-8')
            value.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise BackupError('The backup contains invalid Unicode.') from exc
    return entries


def safety_backup(rows):
    """Make a source-compatible JSON attachment before restoring any keys."""
    document = {'exportedAt': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                'keyCount': len(rows), 'data': rows}
    raw = json.dumps(document, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(raw) > MAX_JSON:
        raise BackupError('The PostgreSQL safety backup exceeds 64 MB.')
    compressed = len(raw) > GZIP_THRESHOLD
    output = gzip.compress(raw) if compressed else raw
    if len(output) > MAX_ARCHIVE:
        raise BackupError('The PostgreSQL safety backup exceeds 24 MB.')
    return output, 'pre-restore-postgresql.json.gz' if compressed else 'pre-restore-postgresql.json'


async def restore(url, entries, send_backup):
    """Lock bot_kv, deliver a consistent backup, then commit every supplied key."""
    connection = await psycopg.AsyncConnection.connect(url, connect_timeout=10)
    committing = False
    try:
        try:
            async with connection.transaction():
                await connection.execute("SET LOCAL lock_timeout = '5s'")
                await connection.execute("SET LOCAL statement_timeout = '30s'")
                await connection.execute('LOCK TABLE bot_kv IN SHARE ROW EXCLUSIVE MODE')
                await connection.execute(
                    'EXPLAIN INSERT INTO bot_kv ("key", "value", updated_at) VALUES (%s, %s, NOW()) '
                    'ON CONFLICT ("key") DO UPDATE SET "value" = EXCLUDED."value", updated_at = NOW()',
                    ('', ''),
                )
                snapshot, size = {}, 0
                async with connection.cursor(name='liability_restore_snapshot') as cursor:
                    await cursor.execute('SELECT "key", "value" FROM bot_kv ORDER BY "key"')
                    async for key, value in cursor:
                        if not isinstance(key, str) or not isinstance(value, str):
                            raise BackupError('The PostgreSQL bot_kv table contains non-text data.')
                        size += len(key.encode('utf-8')) + len(value.encode('utf-8'))
                        if size > MAX_JSON:
                            raise BackupError('The PostgreSQL safety backup exceeds 64 MB.')
                        snapshot[key] = value
                backup, filename = await asyncio.to_thread(safety_backup, snapshot)
                try:
                    await asyncio.wait_for(send_backup(backup, filename), timeout=SEND_TIMEOUT)
                except Exception as exc:
                    raise BackupDeliveryError from exc
                async with connection.cursor() as cursor:
                    await cursor.executemany(
                        'INSERT INTO bot_kv ("key", "value", updated_at) VALUES (%s, %s, NOW()) '
                        'ON CONFLICT ("key") DO UPDATE SET "value" = EXCLUDED."value", updated_at = NOW()',
                        entries.items(),
                    )
                committing = True
        except Exception as exc:
            if committing:
                raise CommitUncertain from exc
            raise
    finally:
        try:
            await connection.close()
        except (psycopg.Error, OSError) as exc:
            logging.warning('PostgreSQL connection close failed: %s', type(exc).__name__)
    return len(entries)
