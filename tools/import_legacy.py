"""Preview or import supported records from the JavaScript bot's JSON export.

The export is never modified. Existing records are preserved unless --overwrite
is explicitly requested. Unsupported categories require --allow-partial.
"""
import argparse
import datetime
import gzip
import json
import os
import re
import sqlite3
import sys
import time
import traceback
from collections import Counter
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from utils import db
from utils.dbrestore import current_database
from utils.import_errors import IMPORT_FAILURE_CODES

MAX_EXPORT = 64 * 1024 * 1024
MAX_ID = 2**63 - 1
NAME = re.compile(r'^[a-z0-9][a-z0-9_-]{0,99}$')


class LegacySchemaError(ValueError):
    """The current database cannot execute the planned import."""


def failure_reason(phase, exc):
    if phase == 'lock' and isinstance(exc, BlockingIOError):
        return 'database_busy'
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, 'sqlite_errorcode', 0) & 0xff
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return 'database_busy'
    if phase == 'input':
        if isinstance(exc, OSError) and not isinstance(exc, gzip.BadGzipFile):
            return 'export_unavailable'
        if isinstance(exc, (ValueError, TypeError, OverflowError, EOFError, RecursionError, gzip.BadGzipFile)):
            return 'invalid_export'
    if phase == 'unsupported' and isinstance(exc, ValueError):
        return 'unsupported'
    if phase == 'lock' and isinstance(exc, OSError):
        return 'database_unavailable'
    if phase == 'database' and isinstance(exc, (ValueError, OSError, sqlite3.Error, RuntimeError)):
        return 'database_unavailable'
    if phase == 'preview':
        if isinstance(exc, LegacySchemaError):
            return 'database_schema'
        if isinstance(exc, (OSError, sqlite3.Error)):
            return 'database_unavailable'
    if phase == 'backup' and isinstance(exc, (OSError, sqlite3.Error, ValueError)):
        return 'safety_backup'
    if phase == 'write' and isinstance(exc, (OSError, sqlite3.Error)):
        return 'write_failed'
    return 'internal'


def object_hook(value):
    if value.get('__type') == 'Map':
        entries = value.get('entries')
        if not isinstance(entries, list):
            raise ValueError('Invalid legacy map.')
        try:
            return dict(entries)
        except (TypeError, ValueError) as exc:
            raise ValueError('Invalid legacy map entries.') from exc
    if value.get('__type') == 'Set':
        entries = value.get('values')
        if not isinstance(entries, list):
            raise ValueError('Invalid legacy set.')
        return entries
    return value


def read_export(path):
    path = Path(path)
    opener = gzip.open if path.suffix.lower() == '.gz' else open
    with opener(path, 'rb') as source:
        raw = source.read(MAX_EXPORT + 1)
    if len(raw) > MAX_EXPORT:
        raise ValueError('Legacy export exceeds 64 MB after decompression.')
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), dict):
        raise ValueError('Expected the JavaScript bot db export format.')
    data = {}
    for key, value in payload['data'].items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError('Legacy export contains an invalid record.')
        data[key] = json.loads(value, object_hook=object_hook)
    return data


def number(value):
    text = str(value)
    if not text.isdigit() or not 0 < int(text) <= MAX_ID:
        raise ValueError('Invalid Discord ID.')
    return int(text)


def identifier(value):
    name = str(value).lower()
    if not NAME.fullmatch(name):
        raise ValueError('Invalid command name.')
    return name


def text_value(value, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError('Invalid text.')
    return value


def build_plan(data, *, overwrite=False):
    """Return parameterized insertions and explicit categories requiring review."""
    plan, unsupported = [], Counter()
    def add(category, statement, values):
        plan.append((category, statement, values))
    def upsert(category, table, columns, values, key):
        columns = tuple(columns)
        statement = f"INSERT {'INTO' if overwrite else 'OR IGNORE INTO'} {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})"
        if overwrite:
            updates = [name for name in columns if name not in key]
            statement += (f" ON CONFLICT({','.join(key)}) DO UPDATE SET " +
                          ','.join(f'{name}=excluded.{name}' for name in updates)) if updates else ' ON CONFLICT DO NOTHING'
        add(category, statement, values)
    def mapping(value, category):
        if not isinstance(value, dict):
            unsupported[category] += 1
            return {}
        return value
    def reject(category):
        unsupported[category] += 1

    economy = mapping(data.get('economy', {}), 'economy.invalid')
    accounts = {}
    for key, value in economy.items():
        try:
            key = str(key)
            kind, _, uid = key.partition('-')
            if key.isdigit():
                uid, kind = key, 'wallet'
            if kind not in ('wallet', 'daily', 'weekly', 'monthly', 'work', 'crime'):
                reject('economy.other'); continue
            uid = number(uid)
            if type(value) not in (int, float) or value < 0 or value > 2**53 - 1:
                raise ValueError('Invalid economy value.')
            accounts.setdefault(uid, {})[kind] = int(value if kind == 'wallet' else value / 1000)
        except (ValueError, OverflowError):
            reject('economy.invalid')
    for uid, values in accounts.items():
        fields = tuple(key for key in ('wallet', 'daily', 'weekly', 'monthly', 'work', 'crime') if key in values)
        upsert('economy', 'economy_accounts', ('user_id', *fields), (uid, *(values[key] for key in fields)), ('user_id',))

    for key, value in mapping(data.get('xp', {}), 'xp.invalid').items():
        try:
            guild_id, user_id = str(key).split('-', 1)
            guild_id, user_id = number(guild_id), number(user_id)
            level, xp = value['level'], value['xp']
            if type(level) is not int or type(xp) is not int or not 0 <= level <= 10000 or not 0 <= xp < (level + 1) * 100:
                raise ValueError('Invalid level.')
            need = 5 * level**2 + 50 * level + 100
            scaled = xp * need // ((level + 1) * 100)
            total = 5 * level * (level - 1) * (2 * level - 1) // 6 + 25 * level * (level - 1) + 100 * level + scaled
            upsert('xp', 'levels', ('guild_id', 'user_id', 'level', 'xp', 'total'),
                   (guild_id, user_id, level, scaled, total), ('guild_id', 'user_id'))
        except (ValueError, TypeError, KeyError):
            reject('xp.invalid')

    for user, value in mapping(data.get('birthdays', {}), 'birthdays.invalid').items():
        try:
            uid = number(user)
            day, month = value['day'], value['month']
            if type(day) is not int or type(month) is not int:
                raise ValueError('Invalid birthday.')
            datetime.date(2000, month, day)
            upsert('birthdays', 'birthdays', ('user_id', 'day', 'month'), (uid, day, month), ('user_id',))
            if value.get('announcedYear'):
                reject('birthdays.announcements')
        except (ValueError, TypeError, KeyError):
            reject('birthdays.invalid')

    for key, value in mapping(data.get('afk', {}), 'afk.invalid').items():
        try:
            guild, user = str(key).split('-', 1)
            reason = value if isinstance(value, str) else value['reason']
            since = 0 if isinstance(value, str) else value.get('since', 0)
            if type(since) not in (int, float) or not 0 <= since <= MAX_ID:
                raise ValueError('Invalid AFK time.')
            upsert('afk', 'afk', ('guild_id', 'user_id', 'reason', 'since'),
                   (number(guild), number(user), text_value(reason, 1000), int(since / 1000)), ('guild_id', 'user_id'))
        except (ValueError, TypeError, KeyError):
            reject('afk.invalid')

    for user, words in mapping(data.get('highlights', {}), 'highlights.invalid').items():
        try:
            uid = number(user)
            if not isinstance(words, list):
                raise ValueError('Invalid highlights.')
            if overwrite:
                words = [text_value(word, 200).strip().casefold() for word in words]
                add('highlights', 'DELETE FROM highlights WHERE user_id=?', (uid,))
            for word in words:
                try:
                    word = text_value(word, 200).strip().casefold()
                    upsert('highlights', 'highlights', ('user_id', 'word'), (uid, word), ('user_id', 'word'))
                except ValueError:
                    reject('highlights.invalid')
        except ValueError:
            reject('highlights.invalid')

    cfg = mapping(data.get('guild_configs', {}), 'guild_configs.invalid')
    known = {'autoroles', 'birthdayChannel', 'userTimezones', 'customCommands', 'aliases', 'autoResponders',
             'pingOnJoinConfig', 'levelingEnabled', 'welcomeConfig', 'goodbyeConfig', 'joinToCreate',
             'starboardConfig', 'bumpReminder', 'counters', 'moderationEnabled', 'moderationCustom',
             'disabledCommands', 'ignoreList', 'reactionTriggers', 'antiraidConfig', 'blacklistWords',
             'confessions', 'fakePerms', 'antinukeConfig', 'filterConfig'}
    for field, values in cfg.items():
        if field not in known:
            if values:
                reject('guild_configs.' + field)
            continue
        values = mapping(values, 'guild_configs.' + field + '.invalid')
        for key, value in values.items():
            try:
                if field == 'autoroles':
                    guild, role = number(key), number(value)
                    if overwrite:
                        add('autoroles', 'DELETE FROM autoroles WHERE guild_id=?', (guild,))
                        upsert('autoroles', 'autoroles', ('guild_id', 'role_id'), (guild, role), ('guild_id', 'role_id'))
                    else:
                        add('autoroles', 'INSERT OR IGNORE INTO autoroles (guild_id,role_id) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM autoroles WHERE guild_id=?)', (guild, role, guild))
                elif field == 'birthdayChannel':
                    upsert('birthday_channels', 'birthday_channels', ('guild_id', 'channel_id'), (number(key), number(value)), ('guild_id',))
                elif field == 'userTimezones':
                    from zoneinfo import ZoneInfo
                    zone = text_value(value, 200)
                    ZoneInfo(zone)
                    upsert('timezones', 'user_tz', ('user_id', 'zone'), (number(key), zone), ('user_id',))
                elif field == 'levelingEnabled':
                    if type(value) is not bool:
                        raise ValueError('Invalid leveling setting.')
                    if overwrite:
                        add('leveling', "INSERT INTO leveling_config (guild_id,enabled,style) VALUES (?,?,'Default') ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled", (number(key), int(value)))
                    else:
                        add('leveling', "INSERT OR IGNORE INTO leveling_config (guild_id,enabled,style) VALUES (?,?,'Default')", (number(key), int(value)))
                elif field == 'pingOnJoinConfig':
                    guild = number(key)
                    if not isinstance(value, dict) or type(value.get('enabled', False)) is not bool or not isinstance(value.get('channels', []), list):
                        raise ValueError('Invalid ping-on-join settings.')
                    channels = list(dict.fromkeys(number(channel) for channel in value.get('channels', [])))
                    if len(channels) > 25:
                        raise ValueError('Too many ping-on-join channels.')
                    if overwrite:
                        add('ping_on_join', 'DELETE FROM ping_on_join_channels WHERE guild_id=?', (guild,))
                    for channel in channels:
                        if overwrite:
                            upsert('ping_on_join', 'ping_on_join_channels', ('guild_id', 'channel_id'), (guild, channel), ('guild_id', 'channel_id'))
                        else:
                            add('ping_on_join', 'INSERT OR IGNORE INTO ping_on_join_channels (guild_id,channel_id) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM ping_on_join WHERE guild_id=?)', (guild, channel, guild))
                    upsert('ping_on_join', 'ping_on_join', ('guild_id', 'enabled'), (guild, int(value.get('enabled', False) and bool(channels))), ('guild_id',))
                elif field in ('customCommands', 'aliases'):
                    guild, name = str(key).split('-', 1)
                    guild, name = number(guild), identifier(name)
                    if field == 'customCommands':
                        upsert('custom_commands', 'custom_responses', ('guild_id', 'name', 'response'), (guild, name, text_value(value, 3500)), ('guild_id', 'name'))
                    else:
                        upsert('aliases', 'custom_aliases', ('guild_id', 'name', 'target'), (guild, name, identifier(value)), ('guild_id', 'name'))
                elif field == 'autoResponders':
                    guild = number(key)
                    if not isinstance(value, list):
                        raise ValueError('Invalid responders.')
                    entries = []
                    for item in value:
                        try:
                            trigger = text_value(item['trigger'], 200).strip().lower()
                            response = text_value(item['response'], 1900)
                            exact = item.get('exact', False)
                            if type(exact) is not bool:
                                raise ValueError('Invalid responder matching mode.')
                            entries.append((trigger, response, int(exact)))
                        except (KeyError, TypeError, ValueError):
                            raise ValueError('Invalid responder.') from None
                    if overwrite:
                        add('responders', 'DELETE FROM phrase_responders WHERE guild_id=?', (guild,))
                    for trigger, response, exact in entries:
                        upsert('responders', 'phrase_responders', ('guild_id', 'trigger', 'response', 'exact'),
                               (guild, trigger, response, exact), ('guild_id', 'trigger'))
                elif field in ('welcomeConfig', 'goodbyeConfig'):
                    # The source also stores a separate logging channel under log-<guild>.
                    if str(key).startswith('log-'):
                        reject('guild_configs.welcomeConfig.logging')
                        continue
                    kind = 'greet' if field == 'welcomeConfig' else 'farewell'
                    message = text_value(value['message'], 3500)
                    message = message.replace('{user}', '{user.mention}' if kind == 'greet' else '{user.name}')
                    message = message.replace('{server}', '{guild.name}').replace('{count}', '{guild.count}')
                    upsert('greetings', 'greetings', ('guild_id', 'kind', 'channel_id', 'data', 'delete_after'),
                           (number(key), kind, number(value['channelId']), json.dumps({'style': 'normal', 'message': message}), 0),
                           ('guild_id', 'kind'))
                elif field == 'joinToCreate':
                    guild, creator = number(key), number(value['triggerVcId'])
                    category = number(value['categoryId']) if value.get('categoryId') else None
                    statement = ('INSERT OR IGNORE INTO vm_config (guild_id,category_id,creator_id,interface_id,shortcut) '
                                 'VALUES (?,?,?,NULL,1)')
                    if overwrite:
                        statement = ('INSERT INTO vm_config (guild_id,category_id,creator_id,interface_id,shortcut) '
                                     'VALUES (?,?,?,NULL,1) ON CONFLICT(guild_id) DO UPDATE SET '
                                     'category_id=excluded.category_id,creator_id=excluded.creator_id WHERE shortcut=1')
                    add('join_to_create', statement, (guild, category, creator))
                elif field == 'starboardConfig':
                    threshold = value.get('threshold', 3)
                    if type(threshold) is not int or not 1 <= threshold <= 100:
                        raise ValueError('Invalid threshold.')
                    upsert('starboard', 'starboard_config', ('guild_id', 'channel_id', 'threshold'),
                           (number(key), number(value['channelId']), threshold), ('guild_id',))
                elif field == 'bumpReminder':
                    last = value.get('lastBump', 0)
                    reminded = value.get('reminded', False)
                    if type(last) not in (int, float) or not 0 <= last <= MAX_ID or type(reminded) is not bool:
                        raise ValueError('Invalid reminder.')
                    due = int(last / 1000) + 7200 if last else None
                    upsert('bump', 'bump_reminders', ('guild_id', 'channel_id', 'due', 'sent'),
                           (number(key), number(value['channelId']), due, int(reminded)), ('guild_id',))
                elif field == 'counters':
                    guild, name = str(key).split('-', 1)
                    kind, count = value['type'], value['count']
                    if kind not in ('members', 'bots', 'all', 'custom') or type(count) is not int or not 0 <= count <= MAX_ID:
                        raise ValueError('Invalid counter.')
                    upsert('counters', 'channel_counters', ('guild_id', 'name', 'channel_id', 'kind', 'value'),
                           (number(guild), text_value(name, 80), number(value['channelId']), kind, count), ('guild_id', 'name'))
                elif field == 'moderationEnabled':
                    if type(value) is not bool:
                        raise ValueError('Invalid moderation setting.')
                    upsert('command_policy', 'moderation_policy', ('guild_id', 'enabled'),
                           (number(key), int(value)), ('guild_id',))
                elif field in ('moderationCustom', 'disabledCommands', 'ignoreList'):
                    guild = number(key)
                    if not isinstance(value, list):
                        raise ValueError('Invalid command policy.')
                    table, column = {'moderationCustom': ('moderation_policy_commands', 'command'),
                                     'disabledCommands': ('disabled_commands', 'command'),
                                     'ignoreList': ('ignored_command_users', 'user_id')}[field]
                    entries = [number(entry) if field == 'ignoreList' else identifier(entry) for entry in value]
                    if overwrite:
                        add('command_policy', f'DELETE FROM {table} WHERE guild_id=?', (guild,))
                    for entry in entries:
                        upsert('command_policy', table, ('guild_id', column), (guild, entry), ('guild_id', column))
                elif field == 'reactionTriggers':
                    guild = number(key)
                    if not isinstance(value, list):
                        raise ValueError('Invalid reaction triggers.')
                    entries = [(text_value(item['trigger'], 200).strip().lower(), text_value(item['emoji'], 200)) for item in value]
                    if overwrite:
                        add('reaction_triggers', 'DELETE FROM reaction_triggers WHERE guild_id=?', (guild,))
                    for trigger, emoji in entries:
                        upsert('reaction_triggers', 'reaction_triggers', ('guild_id', 'trigger', 'emoji'),
                               (guild, trigger, emoji), ('guild_id', 'trigger', 'emoji'))
                elif field == 'antiraidConfig':
                    enabled, action = value.get('enabled', False), value.get('action', 'kick')
                    threshold, window = value.get('joinThreshold', 10), value.get('joinWindow', 10000)
                    if (type(enabled) is not bool or action not in ('kick', 'ban', 'mute') or
                            type(threshold) is not int or not 1 <= threshold <= 1000 or
                            type(window) is not int or window % 1000 or not 1000 <= window <= 86400000):
                        raise ValueError('Invalid anti-raid settings.')
                    upsert('antiraid', 'anti_raid', ('guild_id', 'enabled', 'action', 'threshold', 'window'),
                           (number(key), int(enabled), action, threshold, window // 1000), ('guild_id',))
                elif field == 'antinukeConfig':
                    guild = number(key)
                    enabled, punishment = value.get('enabled', False), value.get('punishment', 'ban')
                    threshold, recovery = value.get('threshold', 3), value.get('recovery', True)
                    whitelist, owners, modules = value.get('whitelist', []), value.get('extraOwners', []), value.get('modules', {})
                    names = ('ban', 'kick', 'channelDelete', 'channelCreate', 'roleDelete', 'roleCreate', 'webhook',
                             'dangerousRole', 'botAdd', 'prune', 'everyoneMention', 'guildUpdate', 'integrationUpdate')
                    if (type(enabled) is not bool or punishment not in ('ban', 'kick', 'strip') or
                            type(threshold) is not int or not 1 <= threshold <= 1000000 or type(recovery) is not bool or
                            not isinstance(whitelist, list) or not isinstance(owners, list) or not isinstance(modules, dict) or
                            any(name not in names or type(state) is not bool for name, state in modules.items())):
                        raise ValueError('Invalid AntiNuke settings.')
                    whitelist, owners = [number(user) for user in whitelist], [number(user) for user in owners]
                    upsert('antinuke', 'antinuke', ('guild_id', 'enabled', 'punishment'), (guild, int(enabled), punishment), ('guild_id',))
                    upsert('antinuke', 'antinuke_source_options', ('guild_id', 'threshold', 'recovery'),
                           (guild, threshold, int(recovery)), ('guild_id',))
                    upsert('antinuke', 'antinuke_runtime_threshold', ('guild_id', 'count'), (guild, threshold), ('guild_id',))
                    for table, users in (('whitelist', whitelist), ('extraowners', owners)):
                        if overwrite:
                            add('antinuke', f'DELETE FROM {table} WHERE guild_id=?', (guild,))
                        for user in users:
                            upsert('antinuke', table, ('guild_id', 'user_id'), (guild, user), ('guild_id', 'user_id'))
                    for name in names:
                        state = int(modules.get(name, True))
                        for table in ('antinuke_source_modules', 'antinuke_runtime_modules'):
                            upsert('antinuke', table, ('guild_id', 'name', 'enabled'), (guild, name, state), ('guild_id', 'name'))
                elif field == 'filterConfig':
                    from cogs.sourcefilter import default_config
                    guild = number(key)
                    result = default_config()
                    flags = {'enabled': 'enabled', 'links': 'links', 'invites': 'invites', 'caps': 'caps',
                             'spam': 'spam', 'mentions': 'mentions', 'emojiSpam': 'emojispam', 'nsfwLinks': 'nsfwlinks'}
                    for source, target in flags.items():
                        flag = value.get(source, False)
                        if type(flag) is not bool:
                            raise ValueError('Invalid filter flag.')
                        result[target] = flag
                    for source, target, default in (('maxMentions', 'max_mentions', 5), ('maxEmojis', 'max_emojis', 7)):
                        limit = value.get(source, default)
                        if type(limit) is not int or not 1 <= limit <= 1000:
                            raise ValueError('Invalid filter limit.')
                        result[target] = limit
                    words, domains = value.get('words', []), value.get('nsfwDomains', result['domains'])
                    if not isinstance(words, list) or not isinstance(domains, list):
                        raise ValueError('Invalid filter lists.')
                    result['words'] = [text_value(word, 200).strip().lower() for word in words]
                    result['domains'] = [text_value(domain, 255).strip().lower() for domain in domains]
                    punishments = value.get('punishments', {})
                    rule_names = {'words': 'words', 'links': 'links', 'invites': 'invites', 'caps': 'caps',
                                  'spam': 'spam', 'mentions': 'mentions', 'emojiSpam': 'emojispam', 'nsfwLinks': 'nsfwlinks'}
                    if not isinstance(punishments, dict):
                        raise ValueError('Invalid filter punishments.')
                    for rule, punishment in punishments.items():
                        if rule not in rule_names or not isinstance(punishment, dict) or punishment.get('type') != 'mute':
                            raise ValueError('Invalid filter punishment.')
                        minutes = punishment.get('minutes')
                        if type(minutes) is not int or not 1 <= minutes <= 40320:
                            raise ValueError('Invalid filter duration.')
                        result['punishments'][rule_names[rule]] = minutes
                    all_exemptions, all_general = cfg.get('automodExempt', {}), cfg.get('_generalCfg', {})
                    if not isinstance(all_exemptions, dict) or not isinstance(all_general, dict):
                        raise ValueError('Invalid filter exemptions.')
                    exemptions = all_exemptions.get(str(key), {})
                    general = all_general.get(str(key), {})
                    if not isinstance(exemptions, dict) or not isinstance(general, dict):
                        raise ValueError('Invalid filter exemptions.')
                    security = general.get('securityWhitelist', {})
                    if not isinstance(security, dict):
                        raise ValueError('Invalid filter exemptions.')
                    roles, channels, security_channels = exemptions.get('roles', []), exemptions.get('channels', []), security.get('channels', [])
                    if not all(isinstance(items, list) for items in (roles, channels, security_channels)):
                        raise ValueError('Invalid filter exemptions.')
                    result['roles'] = list(dict.fromkeys(number(role) for role in roles))
                    result['channels'] = list(dict.fromkeys(number(channel) for channel in channels + security_channels))
                    upsert('source_filter', 'source_filters', ('guild_id', 'config'), (guild, json.dumps(result)), ('guild_id',))
                elif field == 'blacklistWords':
                    guild = number(key)
                    if not isinstance(value, list):
                        raise ValueError('Invalid blacklist.')
                    words = [text_value(word, 200).strip().casefold() for word in value]
                    if overwrite:
                        add('blacklist', 'DELETE FROM banned_words WHERE guild_id=?', (guild,))
                    for word in words:
                        upsert('blacklist', 'banned_words', ('guild_id', 'word'), (guild, word), ('guild_id', 'word'))
                elif field == 'confessions':
                    upsert('confessions', 'confession_settings', ('guild_id', 'channel_id'),
                           (number(key), number(value)), ('guild_id',))
                elif field == 'fakePerms':
                    guild, role = str(key).split('-', 1)
                    guild, role = number(guild), number(role)
                    if not isinstance(value, list):
                        raise ValueError('Invalid permission labels.')
                    labels = [text_value(label, 100).strip() for label in value]
                    if overwrite:
                        add('fake_permissions', 'DELETE FROM fake_permission_labels WHERE guild_id=? AND role_id=?', (guild, role))
                    for label in labels:
                        upsert('fake_permissions', 'fake_permission_labels', ('guild_id', 'role_id', 'label'),
                               (guild, role, label), ('guild_id', 'role_id', 'label'))
            except (ValueError, TypeError, KeyError, OverflowError):
                reject('guild_configs.' + field + '.invalid')

    for guild, channel in mapping(data.get('music_247', {}), 'music_247.invalid').items():
        try:
            upsert('music_247', 'music_settings', ('guild_id', 'stay', 'stay_channel'),
                   (number(guild), 1, number(channel)), ('guild_id',))
        except (ValueError, TypeError):
            reject('music_247.invalid')

    for guild, channel in mapping(data.get('bot_vc_last', {}), 'bot_vc_last.invalid').items():
        try:
            upsert('voice_last', 'voice_last_channels', ('guild_id', 'channel_id'),
                   (number(guild), number(channel)), ('guild_id',))
        except (ValueError, TypeError):
            reject('bot_vc_last.invalid')

    for key, value in data.items():
        if key not in ('economy', 'xp', 'birthdays', 'afk', 'highlights', 'guild_configs', 'music_247', 'bot_vc_last') and value:
            reject(key)
    return plan, unsupported


def preview(connection, plan):
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {(statement.split(' INTO ', 1)[1] if ' INTO ' in statement else statement.split(' FROM ', 1)[1]).split(' ', 1)[0].split('(', 1)[0] for _, statement, _ in plan}
    missing = sorted(required - tables)
    if missing:
        raise LegacySchemaError('Current database is missing tables; start the bot once before importing: ' + ', '.join(missing))
    seen = set()
    for _, statement, values in plan:
        if statement in seen:
            continue
        try:
            connection.execute('EXPLAIN ' + statement, values).fetchone()
        except sqlite3.Error as exc:
            if isinstance(exc, sqlite3.OperationalError) and getattr(exc, 'sqlite_errorcode', 0) & 0xff == sqlite3.SQLITE_ERROR:
                raise LegacySchemaError('The current database schema is incompatible with this import.') from exc
            raise
        seen.add(statement)
    return Counter(category for category, _, _ in plan)


def safety_backup(connection):
    directory = Path('data/restore-safety')
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / f'legacy-import-{time.time_ns()}.db'
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(path)) as backup:
            connection.backup(backup)
            if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Safety backup failed integrity check.')
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export', help='JSON or JSON.gz produced by the JavaScript bot db export')
    parser.add_argument('--apply', action='store_true', help='apply supported records')
    parser.add_argument('--bot-stopped', action='store_true', help='confirm every bot instance is stopped')
    parser.add_argument('--allow-partial', action='store_true', help='accept the reported unsupported categories')
    parser.add_argument('--overwrite', action='store_true', help='replace matching supported records')
    parser.add_argument('--diagnostic-exit-codes', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    lock = None
    phase = 'input'
    try:
        data = read_export(args.export)
        plan, unsupported = build_plan(data, overwrite=args.overwrite)
        if args.apply:
            phase = 'preflight'
            if not args.bot_stopped:
                raise ValueError('Stop every bot instance and pass --bot-stopped.')
            phase = 'unsupported'
            if unsupported and not args.allow_partial:
                raise ValueError('Unsupported categories found; inspect the preview before allowing a partial import.')
            phase = 'lock'
            lock = db.acquire_use_lock(exclusive=True)
        phase = 'database'
        target = current_database()
        uri = target.resolve().as_uri() + ('?mode=rw' if args.apply else '?mode=ro')
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            if args.apply:
                connection.execute('PRAGMA synchronous=FULL')
            phase = 'preview'
            counts = preview(connection, plan)
            print('Supported planned records:', dict(counts))
            print('Unsupported categories:', dict(unsupported))
            if args.apply:
                phase = 'backup'
                safety = safety_backup(connection)
                inserted = Counter()
                phase = 'write'
                with connection:
                    for category, statement, values in plan:
                        inserted[category] += connection.execute(statement, values).rowcount
                print('Imported records:', dict(inserted))
                print('Safety backup:', safety)
        return 0
    except Exception as exc:
        print('Legacy import blocked:', exc, file=sys.stderr)
        reason = failure_reason(phase, exc)
        if reason == 'internal':
            traceback.print_exc()
        if args.diagnostic_exit_codes:
            return IMPORT_FAILURE_CODES[reason]
        return 1
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == '__main__':
    sys.exit(main())
