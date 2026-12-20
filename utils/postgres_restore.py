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
from typing import NamedTuple

import psycopg
from psycopg import sql

from utils.dbrestore import MAX_ARCHIVE

MAX_JSON = 64 * 1024 * 1024
GZIP_THRESHOLD = 8 * 1024 * 1024
SEND_TIMEOUT = 60
FALLBACK_TABLE = 'liability_db_read_kv'
FALLBACK_MARKER = 'Liability db read source store v1'


class RestoreResult(NamedTuple):
    count: int
    separate: bool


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


async def source_table(connection):
    """Use our marked alternate store after an incompatible legacy table was found."""
    cursor = await connection.execute(
        "SELECT to_regclass(%s)::text, obj_description(to_regclass(%s), 'pg_class')",
        (FALLBACK_TABLE, FALLBACK_TABLE),
    )
    name, marker = await cursor.fetchone()
    return FALLBACK_TABLE if name and marker == FALLBACK_MARKER else 'bot_kv'


async def lock_and_validate(connection, table):
    """Check write compatibility under a savepoint without changing table data."""
    async with connection.transaction():
        await connection.execute(sql.SQL('LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE').format(sql.Identifier(table)))
        await connection.execute(
            sql.SQL('EXPLAIN INSERT INTO {} ("key", "value", updated_at) VALUES (%s, %s, NOW()) '
                    'ON CONFLICT ("key") DO UPDATE SET "value" = EXCLUDED."value", updated_at = NOW()')
            .format(sql.Identifier(table)), ('', ''),
        )


async def prepare_table(connection):
    """Select or create a source store, preserving incompatible existing tables."""
    # Serializes table discovery/creation between cooperating restore requests.
    await connection.execute('SELECT pg_advisory_xact_lock(%s, %s)', (1919251315, 1089855041))
    table = await source_table(connection)
    cursor = await connection.execute('SELECT to_regclass(%s)::text', (table,))
    exists = (await cursor.fetchone())[0] is not None
    if exists:
        try:
            await lock_and_validate(connection, table)
            return table, table == FALLBACK_TABLE
        except (psycopg.errors.UndefinedColumn, psycopg.errors.InvalidColumnReference,
                psycopg.errors.DatatypeMismatch, psycopg.errors.InvalidTextRepresentation,
                psycopg.errors.WrongObjectType):
            if table == FALLBACK_TABLE:
                raise BackupError('The separate Liability restore table has an incompatible schema.') from None
            table = FALLBACK_TABLE
            cursor = await connection.execute('SELECT to_regclass(%s)::text', (table,))
            if (await cursor.fetchone())[0] is not None:
                raise BackupError('The separate Liability restore table name is already in use.') from None
    await connection.execute(sql.SQL('CREATE TABLE {} ("key" TEXT PRIMARY KEY, "value" TEXT NOT NULL, '
                                     'updated_at TIMESTAMPTZ DEFAULT NOW())').format(sql.Identifier(table)))
    if table == FALLBACK_TABLE:
        await connection.execute(sql.SQL('COMMENT ON TABLE {} IS {}')
                                 .format(sql.Identifier(table), sql.Literal(FALLBACK_MARKER)))
    await lock_and_validate(connection, table)
    return table, table == FALLBACK_TABLE


async def restore(url, entries, send_backup):
    """Prepare a store, deliver a consistent backup, then commit every supplied key."""
    connection = await psycopg.AsyncConnection.connect(url, connect_timeout=10)
    committing = False
    try:
        try:
            async with connection.transaction():
                await connection.execute("SET LOCAL lock_timeout = '5s'")
                await connection.execute("SET LOCAL statement_timeout = '30s'")
                table, separate = await prepare_table(connection)
                snapshot, size = {}, 0
                async with connection.cursor(name='liability_restore_snapshot') as cursor:
                    await cursor.execute(sql.SQL('SELECT "key", "value" FROM {} ORDER BY "key"').format(sql.Identifier(table)))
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
                        sql.SQL('INSERT INTO {} ("key", "value", updated_at) VALUES (%s, %s, NOW()) '
                                'ON CONFLICT ("key") DO UPDATE SET "value" = EXCLUDED."value", updated_at = NOW()')
                        .format(sql.Identifier(table)),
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
    return RestoreResult(len(entries), separate)
