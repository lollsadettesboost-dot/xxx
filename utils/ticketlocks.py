"""Shared locks for opening one ticket per member."""
import asyncio
import fcntl
import os
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
import discord
from utils import db


@asynccontextmanager
async def ticket_open_lock(bot, guild_id, user_id):
    if not hasattr(bot, '_ticket_open_locks'):
        bot._ticket_open_locks = weakref.WeakValueDictionary()
    local = bot._ticket_open_locks.setdefault((guild_id, user_id), asyncio.Lock())
    async with local:
        directory = Path(db.DB_PATH).resolve().parent / '.ticket-locks'
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(directory / f'{int(guild_id)}-{int(user_id)}.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.05)
            yield
        finally:
            os.close(fd)


def ticket_counter_lock(bot, guild_id):
    if not hasattr(bot, '_ticket_counter_locks'):
        bot._ticket_counter_locks = weakref.WeakValueDictionary()
    return bot._ticket_counter_locks.setdefault(guild_id, asyncio.Lock())


async def next_ticket_number(bot, guild_id):
    async with ticket_counter_lock(bot, guild_id):
        async with db.transaction() as connection:
            async with connection.execute('SELECT counter FROM ticket_config WHERE guild_id=?', (guild_id,)) as cursor:
                old = await cursor.fetchone()
            async with connection.execute('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', (guild_id,)) as cursor:
                advanced = await cursor.fetchone()
            number = max((old[0] or 0) if old else 0, (advanced[0] or 0) if advanced else 0) + 1
            await connection.execute('UPDATE ticket_config SET counter=? WHERE guild_id=?', (number, guild_id))
            await connection.execute('INSERT INTO ticket_panel_settings (guild_id,counter) VALUES (?,?) '
                                     'ON CONFLICT(guild_id) DO UPDATE SET counter=excluded.counter', (guild_id, number))
        return number


async def open_ticket_channels(guild, user_id, exclude=None):
    """Count existing tickets, treating lookup failures as occupied slots."""
    rows = await db.fetchall('SELECT channel_id FROM tickets WHERE guild_id=? AND owner_id=? AND open=1',
                             guild.id, user_id)
    result = []
    for (channel_id,) in rows:
        if channel_id == exclude:
            continue
        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(channel_id)
            except discord.NotFound:
                async with db.transaction() as connection:
                    await connection.execute('UPDATE tickets SET open=0 WHERE channel_id=? AND guild_id=? AND open=1',
                                             (channel_id, guild.id))
                    await connection.execute('UPDATE ticket_panel_tickets SET closed=1 WHERE channel_id=? AND guild_id=?',
                                             (channel_id, guild.id))
                continue
            except (discord.HTTPException, AttributeError):
                pass
        # A missing cache entry or permission failure cannot establish deletion.
        result.append(channel_id)
    return result
