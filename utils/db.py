import logging
import os
import fcntl
import sqlite3
import asyncio
from contextlib import asynccontextmanager, closing
from pathlib import Path
import aiosqlite

DEFAULT_DB_PATH = "data/liability.db"
DB_PATH = DEFAULT_DB_PATH
conn: aiosqlite.Connection | None = None
use_lock = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS guilds (guild_id INTEGER PRIMARY KEY, prefix TEXT);
CREATE TABLE IF NOT EXISTS user_prefixes (user_id INTEGER PRIMARY KEY, prefix TEXT);
CREATE TABLE IF NOT EXISTS premium (guild_id INTEGER PRIMARY KEY, expires INTEGER);
CREATE TABLE IF NOT EXISTS antinuke (guild_id INTEGER PRIMARY KEY, enabled INTEGER DEFAULT 0, punishment TEXT DEFAULT 'ban');
CREATE TABLE IF NOT EXISTS whitelist (guild_id INTEGER, user_id INTEGER, PRIMARY KEY (guild_id, user_id));
CREATE TABLE IF NOT EXISTS extraowners (guild_id INTEGER, user_id INTEGER, PRIMARY KEY (guild_id, user_id));
"""


def is_busy_error(exc):
    return (isinstance(exc, sqlite3.OperationalError) and
            getattr(exc, 'sqlite_errorcode', 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))


async def configure_connection(connection):
    """Keep committed writes durable even on SQLite builds with weaker WAL defaults."""
    await connection.execute('PRAGMA synchronous=FULL')


async def open_connection():
    connection = await aiosqlite.connect(DB_PATH)
    try:
        await configure_connection(connection)
        return connection
    except BaseException:
        await connection.close()
        raise


class ManagedConnection:
    """Keep schema operations separate from serialized runtime queries."""
    def __init__(self, primary, runtime):
        self.primary = primary
        self.runtime = runtime
        self.lock = asyncio.Lock()

    def __getattr__(self, name):
        return getattr(self.primary, name)

    async def close(self):
        try:
            await self.runtime.close()
        finally:
            await self.primary.close()


@asynccontextmanager
async def transaction():
    """Run a multi-statement operation on its own connection."""
    connection = await open_connection()
    try:
        await connection.execute('BEGIN IMMEDIATE')
        try:
            yield connection
            await connection.commit()
        except BaseException:
            await connection.rollback()
            raise
    finally:
        await connection.close()


def _other_bot_databases():
    target = Path(DEFAULT_DB_PATH).resolve()
    found = []
    for path in Path("data").glob("*.db"):
        if path.resolve() == target:
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as candidate:
                tables = {row[0] for row in candidate.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        except sqlite3.Error as exc:
            raise RuntimeError(f"Cannot inspect existing database {path}: {exc}") from exc
        if {"guilds", "user_prefixes", "premium"} <= tables:
            found.append(path)
    return found


async def init():
    global conn, DB_PATH, use_lock
    if conn is not None:
        raise RuntimeError('Database is already initialized.')
    os.makedirs("data", exist_ok=True)
    release_use_lock()
    use_lock = acquire_use_lock(exclusive=False)
    try:
        existing = _other_bot_databases()
        if len(existing) > 1 or (existing and Path(DEFAULT_DB_PATH).exists()):
            raise RuntimeError("Multiple bot databases exist; reconcile them before starting the bot.")
        DB_PATH = str(existing[0]) if existing else DEFAULT_DB_PATH
        if existing:
            logging.warning("Database migration pending: stop every bot instance and run tools/migrate_database.py.")
        conn = await open_connection()
        try:
            async with conn.execute('PRAGMA journal_mode=WAL') as cursor:
                mode = (await cursor.fetchone())[0]
            if mode.lower() != 'wal':
                logging.warning('SQLite could not enable WAL; concurrent readers may block writes.')
        except sqlite3.OperationalError as exc:
            if not is_busy_error(exc):
                raise
            logging.warning('SQLite WAL setup was blocked; concurrent readers may block writes.')
        await configure_connection(conn)
        await conn.executescript(SCHEMA)
        await conn.commit()
        runtime = await open_connection()
        conn = ManagedConnection(conn, runtime)
    except BaseException:
        if conn:
            await conn.close()
            conn = None
        release_use_lock()
        raise


def acquire_use_lock(*, exclusive):
    """Prevent an offline restore from running with cooperating bot processes."""
    os.makedirs('data', exist_ok=True)
    fd = os.open('data/.database-use.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def release_use_lock():
    global use_lock
    if use_lock is not None:
        os.close(use_lock)
        use_lock = None


async def fetchone(query, *args):
    active = conn
    async with active.lock:
        async with active.runtime.execute(query, args) as cur:
            return await cur.fetchone()


async def fetchall(query, *args):
    active = conn
    async with active.lock:
        async with active.runtime.execute(query, args) as cur:
            return await cur.fetchall()


async def _write(query, args):
    active = conn
    async with active.lock:
        try:
            async with active.runtime.execute(query, args) as cursor:
                lastrowid = cursor.lastrowid
            await active.runtime.commit()
            return lastrowid
        except BaseException:
            await active.runtime.rollback()
            raise


async def execute(query, *args):
    await _write(query, args)


async def insert(query, *args):
    return await _write(query, args)


async def get_prefix(guild_id):
    row = await fetchone("SELECT prefix FROM guilds WHERE guild_id=?", guild_id)
    return row[0] if row and row[0] else None


async def set_prefix(guild_id, prefix):
    await execute(
        "INSERT INTO guilds (guild_id, prefix) VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET prefix=excluded.prefix",
        guild_id, prefix,
    )
