"""Shared locks for opening one ticket per member."""
import asyncio
import weakref
from utils import db


def ticket_open_lock(bot, guild_id, user_id):
    if not hasattr(bot, '_ticket_open_locks'):
        bot._ticket_open_locks = weakref.WeakValueDictionary()
    return bot._ticket_open_locks.setdefault((guild_id, user_id), asyncio.Lock())


def ticket_counter_lock(bot, guild_id):
    if not hasattr(bot, '_ticket_counter_locks'):
        bot._ticket_counter_locks = weakref.WeakValueDictionary()
    return bot._ticket_counter_locks.setdefault(guild_id, asyncio.Lock())


async def next_ticket_number(bot, guild_id):
    async with ticket_counter_lock(bot, guild_id):
        old = await db.fetchone('SELECT counter FROM ticket_config WHERE guild_id=?', guild_id)
        advanced = await db.fetchone('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', guild_id)
        number = max(old[0] if old else 0, advanced[0] if advanced else 0) + 1
        await db.execute('UPDATE ticket_config SET counter=? WHERE guild_id=?', number, guild_id)
        await db.execute('INSERT INTO ticket_panel_settings (guild_id,counter) VALUES (?,?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET counter=excluded.counter', guild_id, number)
        return number
