"""Durable scraper state, separate from the read-only legacy PostgreSQL store."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

import psycopg

from utils import db

CONFIG = 'liability_video_scrapers_v1'
SOURCES = 'liability_video_sources_v1'
MIGRATIONS = 'liability_video_migrations_v1'


class StoreUnavailable(Exception):
    """The configured scraper database cannot be used."""


class VideoStore:
    def __init__(self):
        self.url = (os.getenv('DATABASE_URL') or '').strip()
        self.ready = not self.url
        self.connection = None
        self.lock = asyncio.Lock()
        self.init_lock = asyncio.Lock()

    async def initialize(self):
        if self.ready:
            return
        async with self.init_lock:
            if self.ready:
                return
            # Migration is per guild and marked even after a reset, so stale
            # SQLite rows cannot resurrect a deleted PostgreSQL configuration.
            configs = await db.fetchall('SELECT guild_id,enabled,target_id,count,interval,randomize,prefix,title,description,footer,colour,next_run FROM video_scrapers')
            sources = await db.fetchall('SELECT guild_id,channel_id,operator_id,label,cursor,item_index FROM video_scraper_sources')
            try:
                async with await psycopg.AsyncConnection.connect(self.url, connect_timeout=8) as connection:
                    await connection.execute('SELECT pg_advisory_xact_lock(%s, %s)', (1919251315, 1089855042))
                    await connection.execute(f'''CREATE TABLE IF NOT EXISTS {CONFIG} (
                        guild_id BIGINT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, target_id BIGINT,
                        count INTEGER NOT NULL DEFAULT 5, interval BIGINT NOT NULL DEFAULT 3600,
                        randomize INTEGER NOT NULL DEFAULT 1, prefix TEXT NOT NULL DEFAULT 'liability',
                        title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', footer TEXT NOT NULL DEFAULT '',
                        colour INTEGER NOT NULL DEFAULT 16777215, next_run BIGINT NOT NULL DEFAULT 0)''')
                    await connection.execute(f'''CREATE TABLE IF NOT EXISTS {SOURCES} (
                        guild_id BIGINT NOT NULL, channel_id BIGINT NOT NULL, operator_id BIGINT NOT NULL,
                        label TEXT NOT NULL DEFAULT '', cursor BIGINT, item_index INTEGER NOT NULL DEFAULT -1,
                        PRIMARY KEY(guild_id, channel_id))''')
                    await connection.execute(f'CREATE TABLE IF NOT EXISTS {MIGRATIONS} (guild_id BIGINT PRIMARY KEY)')
                    await connection.execute(f'INSERT INTO {MIGRATIONS} SELECT guild_id FROM {CONFIG} '
                                             f'UNION SELECT guild_id FROM {SOURCES} ON CONFLICT DO NOTHING')
                    by_guild = {record[0]: record for record in configs}
                    ids = set(by_guild) | {record[0] for record in sources}
                    for guild_id in sorted(ids):
                        result = await connection.execute(f'INSERT INTO {MIGRATIONS} VALUES (%s) ON CONFLICT DO NOTHING RETURNING guild_id', (guild_id,))
                        if not await result.fetchone():
                            continue
                        if guild_id in by_guild:
                            await connection.execute(f'INSERT INTO {CONFIG} VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING', by_guild[guild_id])
                        for record in sources:
                            if record[0] == guild_id:
                                await connection.execute(f'INSERT INTO {SOURCES} VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING', record)
                self.ready = True
            except (psycopg.Error, OSError, asyncio.TimeoutError) as exc:
                logging.warning('Video scraper PostgreSQL storage unavailable (%s).', type(exc).__name__)
                raise StoreUnavailable('Video scraper storage is unavailable. Check PostgreSQL and the current state before retrying.') from exc

    async def close(self):
        async with self.lock:
            if self.connection:
                await self.connection.close()
                self.connection = None

    def _query(self, query):
        return (query.replace('video_scraper_sources', SOURCES)
                     .replace('video_scrapers', CONFIG).replace('?', '%s'))

    async def _execute(self, query, args, result):
        await self.initialize()
        if not self.url:
            return await getattr(db, result)(query, *args)
        async with self.lock:
            try:
                if self.connection is None or self.connection.closed:
                    self.connection = await psycopg.AsyncConnection.connect(self.url, connect_timeout=8, autocommit=True)
                cursor = await self.connection.execute(self._query(query), args)
                if result == 'fetchone':
                    return await cursor.fetchone()
                if result == 'fetchall':
                    return await cursor.fetchall()
            except (psycopg.Error, OSError, asyncio.TimeoutError) as exc:
                if self.connection:
                    await self.connection.close()
                    self.connection = None
                logging.warning('Video scraper PostgreSQL operation failed (%s).', type(exc).__name__)
                raise StoreUnavailable('Video scraper storage is unavailable. Check PostgreSQL and the current state before retrying.') from exc

    async def fetchone(self, query, *args):
        return await self._execute(query, args, 'fetchone')

    async def fetchall(self, query, *args):
        return await self._execute(query, args, 'fetchall')

    async def execute(self, query, *args):
        return await self._execute(query, args, 'execute')

    async def claim(self, guild_id, now, next_run):
        query = ('UPDATE video_scrapers SET next_run=? WHERE guild_id=? AND enabled=1 '
                 'AND next_run<=? RETURNING guild_id')
        await self.initialize()
        if not self.url:
            async with db.transaction() as connection:
                async with connection.execute(query, (next_run, guild_id, now)) as cursor:
                    return await cursor.fetchone() is not None
        return await self.fetchone(query, next_run, guild_id, now) is not None

    @asynccontextmanager
    async def run_guard(self, guild_id):
        await self.initialize()
        if not self.url:
            yield True
            return
        connection = None
        try:
            connection = await psycopg.AsyncConnection.connect(self.url, connect_timeout=8, autocommit=True)
            result = await connection.execute('SELECT pg_try_advisory_lock(%s)', (guild_id,))
            acquired = (await result.fetchone())[0]
        except (psycopg.Error, OSError, asyncio.TimeoutError) as exc:
            if connection:
                await connection.close()
            raise StoreUnavailable('Video scraper storage is unavailable. Check PostgreSQL and the current state before retrying.') from exc
        try:
            yield acquired
        finally:
            await connection.close()

    async def reset(self, guild_id):
        await self.initialize()
        if not self.url:
            async with db.transaction() as connection:
                await connection.execute('DELETE FROM video_scraper_sources WHERE guild_id=?', (guild_id,))
                await connection.execute('DELETE FROM video_scrapers WHERE guild_id=?', (guild_id,))
            return
        async with self.lock:
            try:
                if self.connection is None or self.connection.closed:
                    self.connection = await psycopg.AsyncConnection.connect(self.url, connect_timeout=8, autocommit=True)
                async with self.connection.transaction():
                    await self.connection.execute(f'INSERT INTO {MIGRATIONS} VALUES (%s) ON CONFLICT DO NOTHING', (guild_id,))
                    await self.connection.execute(f'DELETE FROM {SOURCES} WHERE guild_id=%s', (guild_id,))
                    await self.connection.execute(f'DELETE FROM {CONFIG} WHERE guild_id=%s', (guild_id,))
            except (psycopg.Error, OSError, asyncio.TimeoutError) as exc:
                if self.connection:
                    await self.connection.close()
                    self.connection = None
                raise StoreUnavailable('Video scraper storage is unavailable. Check PostgreSQL and the current state before retrying.') from exc
