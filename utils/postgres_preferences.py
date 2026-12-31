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

from tools.import_legacy import MAX_EXPORT, build_plan, execute_plan, number, object_hook, preview, safety_backup, text_value, timestamp
from utils import db, postgres_restore

SOURCE_KEYS = frozenset(('guild_configs', 'music_247', 'bot_vc_last', 'economy', 'xp', 'birthdays', 'afk', 'highlights',
                         'cases', 'warns', 'invite_tracker', 'notify_jobs', 'scraper_cfg', 'scraper_cursor', 'bot_config',
                         'ticket_state'))
KNOWN_OTHER_KEYS = frozenset(('moderation_notes', 'warns', 'giveaways', 'sticky', 'reminders', 'booster_state',
                              'massdm', 'bot_config', 'cases', 'polls', 'todos', 'tags', 'temp_bans',
                              'server_stats', 'mute_history', 'channel_perms', 'scraper_cfg', 'scraper_cursor',
                              'twitter_cfg', 'twitter_cursor', 'notify_jobs', 'invite_tracker', 'premium_system',
                              'ticket_state'))
KNOWN_CONFIG_FIELDS = frozenset(('perksSystemConfig', 'customMessages', 'antiMinorsConfig', 'antinukeConfig',
                                 'ticketConfig', 'filterConfig', 'modlogChannel', 'muteRole', 'reactionRoles',
                                 'automodExempt', 'warnThresholds', 'appealConfig', 'medicConfig', 'pingRoles',
                                 'boosterRoles', '_generalCfg', 'ketoConfig', 'welcomeConfig.logging', 'autoroles',
                                 'birthdayChannel', 'userTimezones', 'customCommands', 'aliases', 'autoResponders',
                                 'pingOnJoinConfig', 'levelingEnabled', 'welcomeConfig', 'goodbyeConfig', 'joinToCreate',
                                 'starboardConfig', 'bumpReminder', 'counters', 'moderationEnabled', 'moderationCustom',
                                 'disabledCommands', 'ignoreList', 'reactionTriggers', 'antiraidConfig', 'blacklistWords',
                                 'confessions', 'fakePerms'))
MAPPING_VERSION = '1'
KNOWN_DIAGNOSTICS = frozenset(('scraper_cfg.sources_need_verification', 'scraper_cfg.existing',
                               'scraper_cursor.existing_or_missing', 'invite_tracker.joined_at',
                               'invite_tracker.records.invalid', 'invite_tracker.records.existing',
                               'warns.records.invalid', 'warns.records.invalid_shape', 'warns.records.invalid_reason',
                               'warns.records.invalid_date', 'warns.records.invalid_moderator', 'warns.records.existing', 'economy.other',
                               'economy.invalid', 'guild_configs._generalCfg.riskSettings',
                               'guild_configs.userTimezones.invalid_user', 'guild_configs.userTimezones.invalid_zone',
                               'guild_configs._generalCfg.riskSettings.invalid',
                               'guild_configs._generalCfg.actionSettings.invalid'))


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
        if key == 'economy' and isinstance(decoded, dict):
            cooldowns = {name: value for name, value in decoded.items()
                         if isinstance(name, str) and name.partition('-')[0] in ('rob', 'bankrupt')}
            revision = hashlib.sha256(('economy-cooldowns-v1\0' + digest).encode('utf-8')).hexdigest()
            prepared['economy.cooldowns.v1'] = (revision, cooldowns)
        if key == 'guild_configs' and isinstance(decoded, dict) and 'ketoConfig' in decoded:
            revision = hashlib.sha256(('keto-v1\0' + digest).encode('utf-8')).hexdigest()
            prepared['guild_configs.ketoConfig.v1'] = (revision, decoded['ketoConfig'])
        if key == 'guild_configs' and isinstance(decoded, dict) and 'userTimezones' in decoded:
            revision = hashlib.sha256(('timezones-v2\0' + digest).encode('utf-8')).hexdigest()
            prepared['guild_configs.userTimezones.v2'] = (revision, decoded['userTimezones'])
        if key == 'guild_configs' and isinstance(decoded, dict) and 'antiMinorsConfig' in decoded:
            revision = hashlib.sha256(('age-v1\0' + digest).encode('utf-8')).hexdigest()
            prepared['guild_configs.antiMinorsConfig.v1'] = (revision, decoded['antiMinorsConfig'])
        if key == 'guild_configs' and isinstance(decoded, dict) and isinstance(decoded.get('_generalCfg'), dict):
            general, tickets = decoded['_generalCfg'], decoded.get('ticketConfig', {})
            revision = hashlib.sha256(('security-v1\0' + digest).encode('utf-8')).hexdigest()
            prepared['guild_configs.security.v1'] = (revision, general)
            if isinstance(tickets, dict):
                panels = {}
                for guild, entry in general.items():
                    if not isinstance(entry, dict):
                        continue
                    ticket_cfg = tickets.get(guild, {})
                    if not isinstance(ticket_cfg, dict):
                        ticket_cfg = {'modRoleId': 'invalid'}
                    if not entry.get('ticketPanels') and not any(name in entry for name in ('ticketCounter', 'noResponseMinutes', 'inactivityMinutes')):
                        continue
                    panels[guild] = {'ticketPanels': entry.get('ticketPanels', []), 'modRoleId': ticket_cfg.get('modRoleId'),
                                     'noResponseMinutes': entry.get('noResponseMinutes', ticket_cfg.get('noResponseMinutes', 15)),
                                     'inactivityMinutes': entry.get('inactivityMinutes', ticket_cfg.get('inactivityMinutes', 120)),
                                     'ticketCounter': entry.get('ticketCounter', 0), 'logChannelId': ticket_cfg.get('logChannelId'),
                                     'categoryId': ticket_cfg.get('categoryId')}
                revision = hashlib.sha256(('ticket-panels-v1\0' + digest).encode('utf-8')).hexdigest()
                prepared['guild_configs.ticketPanels.v1'] = (revision, panels)

    guild = prepared.get('guild_configs', (None, {}))[1]
    bot = prepared.get('bot_config', (None, {}))[1]
    complete = all(key not in rows or key in prepared for key in ('guild_configs', 'bot_config'))
    if complete and isinstance(guild, dict) and isinstance(bot, dict) and ('customMessages' in guild or 'customMessages' in bot):
        messages = guild.get('customMessages') or {}
        override = bot.get('customMessages') or {}
        if isinstance(messages, dict) and isinstance(override, dict):
            combined = {**messages, **override}
        else:
            combined = None
        revision = hashlib.sha256(('custom-messages-v1\0' + str(prepared.get('guild_configs', ('',))[0]) + '\0' +
                                   str(prepared.get('bot_config', ('',))[0])).encode('utf-8')).hexdigest()
        prepared['guild_configs.customMessages.v1'] = (revision, combined)

    def plan_key(key, value):
        if key == 'economy.cooldowns.v1':
            return build_plan({'economy': value})
        if key == 'economy' and isinstance(value, dict):
            value = {name: entry for name, entry in value.items()
                     if not isinstance(name, str) or name.partition('-')[0] not in ('rob', 'bankrupt')}
        if key == 'guild_configs.ketoConfig.v1':
            return build_plan({'guild_configs': {'ketoConfig': value}})
        if key == 'guild_configs.userTimezones.v2':
            return build_plan({'guild_configs': {'userTimezones': value}})
        if key == 'guild_configs.antiMinorsConfig.v1':
            return build_plan({'guild_configs': {'antiMinorsConfig': value}})
        if key == 'guild_configs.ticketPanels.v1':
            return build_plan({'legacy_ticket_panels': value})
        if key == 'guild_configs.security.v1':
            return build_plan({'legacy_security': value})
        if key == 'guild_configs.customMessages.v1':
            return build_plan({'legacy_custom_messages': value})
        if key == 'bot_config' and isinstance(value, dict):
            value = {name: entry for name, entry in value.items() if name != 'customMessages'}
        if key == 'guild_configs' and isinstance(value, dict):
            value = {name: entry for name, entry in value.items() if name not in ('ketoConfig', 'antiMinorsConfig', 'userTimezones', 'customMessages')}
        return build_plan({key: value}, overwrite=True)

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
                    _, skipped = plan_key(key, value)
                    invalid.update(skipped)
                if 'scraper_cfg' in prepared:
                    invalid.pop('scraper_cfg.sources_need_verification', None)
                    if connection.execute('SELECT 1 FROM video_scraper_sources WHERE operator_id=0 LIMIT 1').fetchone():
                        invalid['scraper_cfg.sources_need_verification'] += 1
                connection.commit()
                return Counter(), invalid
            plan, unsupported = [], invalid
            for key, (_, value) in sorted(changed.items(), key=lambda item: item[0] == 'scraper_cursor'):
                operations, skipped = plan_key(key, value)
                plan.extend(operations)
                unsupported.update(skipped)
            for key, (_, value) in prepared.items():
                if key not in changed:
                    _, skipped = plan_key(key, value)
                    unsupported.update(skipped)
            preview(connection, plan)
            # A separate reader sees the committed database while the write lock
            # excludes concurrent writers, giving the safety backup a stable state.
            if plan:
                with closing(sqlite3.connect(uri, uri=True, timeout=10)) as reader:
                    safety_backup(reader)
            counts, conflicts = execute_plan(connection, plan)
            unsupported.update(conflicts)
            if 'scraper_cfg' in prepared:
                unsupported.pop('scraper_cfg.sources_need_verification', None)
                if connection.execute('SELECT 1 FROM video_scraper_sources WHERE operator_id=0 LIMIT 1').fetchone():
                    unsupported['scraper_cfg.sources_need_verification'] += 1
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
    if cog := bot.get_cog('TicketPanels'):
        await cog.refresh_ticket_cache()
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
    if cog := bot.get_cog('Keto'):
        cog.configs.clear()
        for guild, enabled, delete, restricted in await db.fetchall('SELECT guild_id,enabled,delete_original,restricted FROM keto_settings'):
            cog.configs[guild] = {'enabled': bool(enabled), 'delete': bool(delete), 'restricted': bool(restricted), 'channels': set()}
        for guild, channel in await db.fetchall('SELECT guild_id,channel_id FROM keto_channels'):
            cog.get_config(guild)['channels'].add(channel)
    if cog := bot.get_cog('AgeModeration'):
        cog.channels = set(await db.fetchall('SELECT guild_id,channel_id FROM age_channels'))
        cog.configs = {g: (channel, role) for g, channel, role in await db.fetchall('SELECT guild_id,log_channel_id,role_id FROM age_config')}
    if cog := bot.get_cog('ChannelRules'):
        cog.required_media = {(guild, channel) for channel, guild in await db.fetchall('SELECT channel_id,guild_id FROM required_media_channels')}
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


async def refresh_invite_times(bot, rows, unsupported):
    """Use source timestamps only when their saved attribution still matches."""
    cog = bot.get_cog('Tracking')
    if not cog or 'invite_tracker' not in rows:
        return
    try:
        source = json.loads(rows['invite_tracker'][0], object_hook=object_hook)
        if not isinstance(source, dict):
            return
    except (ValueError, TypeError, RecursionError):
        return
    actual = {(guild, user): (inviter, code) for guild, user, inviter, code in
              await db.fetchall('SELECT guild_id,user_id,inviter_id,code FROM invited_by')}
    cached, skipped = {}, False
    for guild, members in source.items():
        try:
            guild = number(guild)
            if not isinstance(members, dict):
                raise ValueError('Invalid invite data.')
        except (ValueError, TypeError):
            skipped = True
            continue
        for user, entry in members.items():
            try:
                user, inviter = number(user), number(entry['inviterId'])
                code, joined = text_value(entry['code'], 200), timestamp(entry['joinedAt'])
                if actual.get((guild, user)) != (inviter, code):
                    skipped = True
                    continue
                cached[guild, user] = (inviter, code, joined)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
                skipped = True
    cog.source_invite_times = cached
    if not skipped:
        unsupported.pop('invite_tracker.joined_at', None)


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
        await refresh_invite_times(bot, rows, unsupported)
    if counts:
        logging.info('[db read] Applied %d supported source operations before connecting.', sum(counts.values()))
    if unsupported or other:
        categories = set(other)
        for category in unsupported:
            if category in KNOWN_DIAGNOSTICS:
                categories.add(category)
            elif category.startswith('guild_configs.') and category.removeprefix('guild_configs.') in KNOWN_CONFIG_FIELDS:
                categories.add(category)
            elif category.startswith('guild_configs.') and category.endswith('.invalid') and category.split('.')[1] in KNOWN_CONFIG_FIELDS:
                categories.add('guild_configs.' + category.split('.')[1] + '.invalid_or_partial')
            elif category.split('.', 1)[0] in SOURCE_KEYS:
                categories.add(category.split('.', 1)[0] + '.invalid_or_partial')
            else:
                categories.add('other')
        logging.warning('[db read] Some source settings or data were not applied (%s); raw PostgreSQL data was retained.',
                        ', '.join(sorted(categories)))
