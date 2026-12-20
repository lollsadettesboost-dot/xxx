"""Apply supported source PostgreSQL preferences to the active SQLite database."""
import asyncio
import hashlib
import json
import logging
import sqlite3
from collections import Counter
from contextlib import closing

import psycopg
from psycopg import sql

from tools.import_legacy import MAX_EXPORT, build_plan, execute_plan, object_hook, preview, safety_backup
from utils import db, postgres_restore

SOURCE_KEYS = frozenset(('guild_configs', 'music_247', 'bot_vc_last', 'economy', 'xp', 'birthdays', 'afk', 'highlights',
                         'cases', 'warns', 'invite_tracker', 'notify_jobs'))
KNOWN_OTHER_KEYS = frozenset(('moderation_notes', 'warns', 'giveaways', 'sticky', 'reminders', 'booster_state',
                              'massdm', 'bot_config', 'cases', 'polls', 'todos', 'tags', 'temp_bans',
                              'server_stats', 'mute_history', 'channel_perms', 'scraper_cfg', 'scraper_cursor',
                              'twitter_cfg', 'twitter_cursor', 'notify_jobs', 'invite_tracker', 'premium_system',
                              'ticket_state'))
KNOWN_CONFIG_FIELDS = frozenset(('perksSystemConfig', 'customMessages', 'antiMinorsConfig', 'antinukeConfig',
                                 'ticketConfig', 'filterConfig', 'modlogChannel', 'muteRole', 'reactionRoles',
                                 'automodExempt', 'warnThresholds', 'appealConfig', 'medicConfig', 'pingRoles',
                                 'boosterRoles', '_generalCfg', 'ketoConfig', 'welcomeConfig.logging'))
MAPPING_VERSION = '1'


async def fetch_source(url):
    """Read a consistent source snapshot without creating or modifying PostgreSQL tables."""
    connection = await psycopg.AsyncConnection.connect(url, connect_timeout=8)
    try:
        async with connection.transaction():
            await connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            rows, size, other = {}, 0, Counter()
            table = await postgres_restore.source_table(connection)
            async with connection.cursor(name='liability_preference_read') as cursor:
                await cursor.execute(sql.SQL('SELECT "key", "value", updated_at FROM {}').format(sql.Identifier(table)))
                async for key, value, updated in cursor:
                    if not isinstance(key, str) or not isinstance(value, str):
                        raise ValueError('Invalid source record.')
                    size += len(key.encode('utf-8')) + len(value.encode('utf-8'))
                    if size > MAX_EXPORT:
                        raise ValueError('Source data exceeds the import limit.')
                    if key in SOURCE_KEYS:
                        rows[key] = (value, str(updated))
                    else:
                        try:
                            present = bool(json.loads(value, object_hook=object_hook))
                        except (ValueError, TypeError, RecursionError):
                            present = True
                        if present:
                            other[key if key in KNOWN_OTHER_KEYS else 'other'] += 1
            return rows, other
    finally:
        await connection.close()


def apply_source(path, rows):
    """Atomically apply each changed source key, leaving unchanged local edits alone."""
    prepared, invalid = {}, Counter()
    for key, (raw, updated) in rows.items():
        digest = hashlib.sha256((MAPPING_VERSION + '\0' + updated + '\0' + raw).encode('utf-8')).hexdigest()
        try:
            decoded = json.loads(raw, object_hook=object_hook)
        except (ValueError, TypeError, RecursionError):
            invalid[key + '.invalid'] += 1
            continue
        prepared[key] = (digest, decoded)
    uri = path.resolve().as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
        try:
            connection.execute('PRAGMA synchronous=FULL')
            connection.execute('BEGIN IMMEDIATE')
            connection.execute('CREATE TABLE IF NOT EXISTS source_import_revisions (key TEXT PRIMARY KEY, revision TEXT NOT NULL)')
            previous = dict(connection.execute('SELECT key, revision FROM source_import_revisions'))
            changed = {key: (revision, value) for key, (revision, value) in prepared.items() if previous.get(key) != revision}
            if not changed:
                for key, (_, value) in prepared.items():
                    _, skipped = build_plan({key: value}, overwrite=True)
                    invalid.update(skipped)
                connection.commit()
                return Counter(), invalid
            plan, unsupported = [], invalid
            for key, (_, value) in changed.items():
                operations, skipped = build_plan({key: value}, overwrite=True)
                plan.extend(operations)
                unsupported.update(skipped)
            for key, (_, value) in prepared.items():
                if key not in changed:
                    _, skipped = build_plan({key: value}, overwrite=True)
                    unsupported.update(skipped)
            preview(connection, plan)
            # A separate reader sees the committed database while the write lock
            # excludes concurrent writers, giving the safety backup a stable state.
            if plan:
                with closing(sqlite3.connect(uri, uri=True, timeout=10)) as reader:
                    safety_backup(reader)
            counts, conflicts = execute_plan(connection, plan)
            unsupported.update(conflicts)
            connection.executemany('INSERT INTO source_import_revisions VALUES (?,?) '
                                   'ON CONFLICT(key) DO UPDATE SET revision=excluded.revision',
                                   [(key, revision) for key, (revision, _) in changed.items()])
            connection.commit()
            return counts, unsupported
        except BaseException:
            connection.rollback()
            raise


async def refresh_caches(bot):
    """Refresh state loaded by cogs before the one-time startup migration."""
    if cog := bot.get_cog('CustomCommands'):
        cog.responses = {(g, n): value for g, n, value in await db.fetchall('SELECT guild_id,name,response FROM custom_responses')}
        cog.aliases = {(g, n): value for g, n, value in await db.fetchall('SELECT guild_id,name,target FROM custom_aliases')}
    if cog := bot.get_cog('Automation'):
        cog.phrase_responders.clear()
        for guild, trigger, response, exact in await db.fetchall('SELECT guild_id,trigger,response,exact FROM phrase_responders'):
            cog.phrase_responders.setdefault(guild, {})[trigger] = (response, bool(exact))
        cog.reaction_triggers.clear()
        for guild, trigger, emoji in await db.fetchall('SELECT guild_id,trigger,emoji FROM reaction_triggers ORDER BY rowid'):
            cog.reaction_triggers.setdefault(guild, []).append((trigger, emoji))
    if cog := bot.get_cog('Music'):
        cog.settings = {g: {'style': style, 'stay': bool(stay), 'stay_channel': channel, 'fair': bool(fair)}
                        for g, style, stay, channel, fair in await db.fetchall('SELECT guild_id,style,stay,stay_channel,fair FROM music_settings')}
    if cog := bot.get_cog('Misc'):
        cog.afk = {(g, u): (reason, since) for g, u, reason, since in await db.fetchall('SELECT guild_id,user_id,reason,since FROM afk')}
    if cog := bot.get_cog('Highlights'):
        cog.words.clear()
        for user, word in await db.fetchall('SELECT user_id,word FROM highlights'):
            cog.words.setdefault(user, set()).add(word)
    if cog := bot.get_cog('WordBlacklist'):
        cog.words.clear()
        for guild, word in await db.fetchall('SELECT guild_id,word FROM banned_words'):
            cog.words.setdefault(guild, set()).add(word)
    if cog := bot.get_cog('SourceFilter'):
        from cogs.sourcefilter import default_config
        cog.configs = {guild: {**default_config(), **json.loads(value)}
                       for guild, value in await db.fetchall('SELECT guild_id,config FROM source_filters')}
    if cog := bot.get_cog('CommandPolicy'):
        cog.disabled_commands.clear()
        cog.ignored_users.clear()
        cog.moderation_custom.clear()
        for guild, name in await db.fetchall('SELECT guild_id,command FROM disabled_commands'):
            cog.disabled_commands.setdefault(guild, set()).add(name)
        for guild, user in await db.fetchall('SELECT guild_id,user_id FROM ignored_command_users'):
            cog.ignored_users.setdefault(guild, set()).add(user)
        cog.moderation_enabled = {g: bool(enabled) for g, enabled in await db.fetchall('SELECT guild_id,enabled FROM moderation_policy')}
        for guild, name in await db.fetchall('SELECT guild_id,command FROM moderation_policy_commands'):
            cog.moderation_custom.setdefault(guild, set()).add(name)


async def synchronize(bot):
    """Import before gateway ready; leave existing settings intact on failure."""
    import os
    from pathlib import Path

    if not os.getenv('DATABASE_URL'):
        return
    try:
        url = postgres_restore.database_url()
        rows, other = await asyncio.wait_for(fetch_source(url), timeout=30)
        counts, unsupported = await asyncio.to_thread(apply_source, Path(db.DB_PATH), rows)
    except (postgres_restore.BackupError, psycopg.Error, OSError, sqlite3.Error, ValueError, TypeError, asyncio.TimeoutError) as exc:
        logging.error('[db read] Could not apply PostgreSQL preferences (%s); existing SQLite data was retained.', type(exc).__name__)
        return
    if rows:
        # Another instance may have applied the same revision while these cogs
        # were loading. Do not connect with stale caches after it commits.
        await refresh_caches(bot)
    if counts:
        logging.info('[db read] Applied %d supported source operations before connecting.', sum(counts.values()))
    if unsupported or other:
        categories = set(other)
        for category in unsupported:
            if category.startswith('guild_configs.') and category.removeprefix('guild_configs.') in KNOWN_CONFIG_FIELDS:
                categories.add(category)
            elif category.split('.', 1)[0] in SOURCE_KEYS:
                categories.add(category.split('.', 1)[0] + '.invalid_or_partial')
            else:
                categories.add('other')
        logging.warning('[db read] Some source settings or data were not applied (%s); raw PostgreSQL data was retained.',
                        ', '.join(sorted(categories)))
