"""Preview or import supported records from the JavaScript bot's JSON export.

The export is never modified. Existing records are preserved unless --overwrite
is explicitly requested. Unsupported categories require --allow-partial.
"""
import argparse
import datetime
import gzip
import hashlib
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


def timestamp(value):
    if type(value) in (int, float):
        if not 0 <= value <= 253402300799999:
            raise ValueError('Invalid timestamp.')
        return int(value / 1000 if value >= 100000000000 else value)
    if isinstance(value, str):
        parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        result = int(parsed.timestamp())
        if 0 <= result <= 253402300799:
            return result
    raise ValueError('Invalid timestamp.')


def optional_date(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError('Invalid date.')
    parsed = datetime.date.fromisoformat(value)
    if value != parsed.isoformat():
        raise ValueError('Invalid date.')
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

    messages = mapping(data.get('legacy_custom_messages', {}), 'guild_configs.customMessages.invalid')
    if messages:
        try:
            if any(name not in ('boost', 'unboost', 'ping') for name in messages):
                reject('guild_configs.customMessages.invalid')
            converted = []
            for name in ('boost', 'unboost', 'ping'):
                value = messages.get(name)
                if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 1800):
                    raise ValueError('Invalid custom message.')
                converted.append(value)
            if any(value is not None for value in converted):
                add('perks.messages', 'INSERT OR IGNORE INTO perks_settings '
                    '(id,enabled,boost_message,unboost_message,ping_message) VALUES (1,0,?,?,?)', tuple(converted))
        except (ValueError, TypeError):
            reject('guild_configs.customMessages.invalid')

    security = mapping(data.get('legacy_security', {}), 'guild_configs._generalCfg.security.invalid')
    for guild, config in security.items():
        try:
            from cogs.risksecurity import PERMISSIONS
            from cogs.securitylimits import ACTIONS, PUNISHMENTS
            guild = number(guild)
            if not isinstance(config, dict):
                raise ValueError('Invalid security settings.')
            limits, punishments = config.get('actionLimits', {}), config.get('actionPunishments', {})
            if not isinstance(limits, dict) or not isinstance(punishments, dict):
                raise ValueError('Invalid action settings.')
            for action in limits.keys() | punishments.keys():
                try:
                    if action not in ACTIONS:
                        raise ValueError('Unknown security action.')
                    limit = limits.get(action)
                    punishment = punishments.get(action)
                    count, seconds = (None, None) if limit is None else (limit['count'], limit['seconds'])
                    if ((limit is not None and (type(count) is not int or not 1 <= count <= 1000000 or
                                               type(seconds) is not int or not 1 <= seconds <= 1000000)) or
                            (punishment is not None and punishment not in PUNISHMENTS)):
                        raise ValueError('Invalid action settings.')
                    add('security.limits', 'INSERT OR IGNORE INTO security_action_settings '
                        '(guild_id,action,count,seconds,punishment) VALUES (?,?,?,?,?)',
                        (guild, action, count, seconds, punishment))
                except (ValueError, TypeError, KeyError):
                    reject('guild_configs._generalCfg.actionSettings.invalid')
            try:
                risky, labels, whitelist = config.get('riskyRoles', {}), config.get('riskyPerms', []), config.get('securityWhitelist', {})
                if not isinstance(risky, dict) or not isinstance(whitelist, dict) or not isinstance(labels, list):
                    raise ValueError('Invalid risky role settings.')
                roles, users, exempt_roles = risky.get('roles', []), whitelist.get('users', []), whitelist.get('roles', [])
                action = risky.get('action', 'strip')
                if (not all(isinstance(items, list) for items in (roles, users, exempt_roles)) or
                        action not in ('strip', 'kick', 'ban') or any(label not in PERMISSIONS for label in labels)):
                    raise ValueError('Invalid risky role settings.')
                role_ids = list(dict.fromkeys(number(item) for item in roles))
                user_ids = list(dict.fromkeys(number(item) for item in users))
                exempt_ids = list(dict.fromkeys(number(item) for item in exempt_roles))
                permissions = list(dict.fromkeys(PERMISSIONS[label] for label in labels))
                if role_ids or permissions or user_ids or exempt_ids or action != 'strip':
                    add('security.risk_config', 'INSERT OR IGNORE INTO risk_config (guild_id,action,permissions) '
                        'SELECT ?,?,? WHERE NOT EXISTS (SELECT 1 FROM risk_roles WHERE guild_id=?) '
                        'AND NOT EXISTS (SELECT 1 FROM risk_exemptions WHERE guild_id=?)',
                        (guild, action, json.dumps(permissions), guild, guild))
                    for role in role_ids:
                        add('security.risk_role', 'INSERT OR IGNORE INTO risk_roles (guild_id,role_id) VALUES (?,?)', (guild, role))
                    for kind, targets in (('user', user_ids), ('role', exempt_ids)):
                        for target in targets:
                            add('security.risk_exemption', 'INSERT OR IGNORE INTO risk_exemptions (guild_id,target_id,kind) VALUES (?,?,?)',
                                (guild, target, kind))
            except (ValueError, TypeError, KeyError):
                reject('guild_configs._generalCfg.riskSettings.invalid')
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            reject('guild_configs._generalCfg.security.invalid')

    legacy_panels = mapping(data.get('legacy_ticket_panels', {}), 'guild_configs._generalCfg.invalid')
    for guild, config in legacy_panels.items():
        try:
            from utils.legacy_ticket import legacy_panel_id
            guild = number(guild)
            panels, mod_role = config.get('ticketPanels', []), config.get('modRoleId')
            if not isinstance(panels, list) or len(panels) > 10000:
                raise ValueError('Invalid ticket panels.')
            mod_role = number(mod_role) if mod_role else None
            try:
                no_response, inactivity, counter = config.get('noResponseMinutes', 15), config.get('inactivityMinutes', 120), config.get('ticketCounter', 0)
                if (type(no_response) is not int or not 1 <= no_response <= 10080 or
                        type(inactivity) is not int or not 1 <= inactivity <= 10080 or
                        type(counter) is not int or not 0 <= counter < MAX_ID):
                    raise ValueError('Invalid ticket settings.')
                log_channel = number(config['logChannelId']) if config.get('logChannelId') else None
                add('ticket_legacy.settings', 'INSERT INTO ticket_panel_settings (guild_id,no_response,inactivity,counter,log_channel) '
                    'VALUES (?,?,?,?,?) ON CONFLICT(guild_id) DO UPDATE SET counter=MAX(ticket_panel_settings.counter,excluded.counter)',
                    (guild, no_response, inactivity, counter, log_channel))
            except (ValueError, TypeError, KeyError, OverflowError):
                reject('guild_configs._generalCfg.ticketSettings.invalid')
            for index, panel in enumerate(panels):
                try:
                    deleted = panel.get('deleted', False)
                    if type(deleted) is not bool:
                        raise ValueError('Invalid ticket panel state.')
                    if deleted:
                        continue
                    name = text_value(panel.get('name') or 'Support', 256)
                    description = panel.get('description') or ''
                    emoji, label = panel.get('buttonEmoji') or '', panel.get('buttonLabel') or ''
                    style = (panel.get('buttonColor') or 'Success').lower()
                    roles, categories = panel.get('supportRoles') or [], panel.get('categories') or []
                    if (not isinstance(description, str) or len(description) > 3500 or
                            not isinstance(emoji, str) or len(emoji) > 200 or
                            not isinstance(label, str) or len(label) > 80 or style not in ('primary', 'secondary', 'success', 'danger') or
                            not isinstance(roles, list) or len(roles) > 20 or not isinstance(categories, list) or len(categories) > 25):
                        raise ValueError('Invalid ticket panel.')
                    roles = list(dict.fromkeys([*(number(role) for role in roles), *([mod_role] if mod_role else [])]))
                    parsed = []
                    for category in categories:
                        category_name, category_emoji = text_value(category.get('name') or 'Ticket', 80), category.get('emoji') or ''
                        if not isinstance(category_emoji, str) or len(category_emoji) > 200:
                            raise ValueError('Invalid ticket category.')
                        parsed.append({'name': category_name, 'emoji': category_emoji})
                    value = {'name': name, 'description': description, 'label': label or ('' if emoji else name[:80]),
                             'emoji': emoji, 'style': style,
                             'parent': number(panel.get('categoryId') or config.get('categoryId')) if panel.get('categoryId') or config.get('categoryId') else None,
                             'transcript': number(panel['transcriptChannelId']) if panel.get('transcriptChannelId') else None,
                             'panel_channel': number(panel['panelChannelId']) if panel.get('panelChannelId') else None,
                             'categories': parsed, 'roles': roles, 'legacy_index': index}
                    add('ticket_legacy.panel', 'INSERT OR IGNORE INTO ticket_panels (id,guild_id,data,deleted) VALUES (?,?,?,0)',
                        (legacy_panel_id(guild, index), guild, json.dumps(value, ensure_ascii=False)))
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    reject('guild_configs._generalCfg.ticketPanels.invalid')
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            reject('guild_configs._generalCfg.ticketPanels.invalid')

    for channel, record in mapping(data.get('ticket_state', {}), 'ticket_state.invalid').items():
        try:
            from utils.legacy_ticket import legacy_panel_id
            channel, guild, owner = number(channel), number(record['guildId']), number(record['creatorId'])
            ticket_number = number(record['ticketNum'])
            opened = number(record['openedAt']) // 1000
            activity = number(record.get('lastActivity', record['openedAt'])) // 1000
            closed, sent = record.get('closed', False), record.get('creatorMsgSent', False)
            index, roles = record.get('panelIdx'), record.get('supportRoles', [])
            if (type(closed) is not bool or type(sent) is not bool or
                    (index is not None and (type(index) is not int or not 0 <= index < 10000)) or
                    not isinstance(roles, list) or len(roles) > 25 or not 0 < opened <= activity):
                raise ValueError('Invalid legacy ticket record.')
            panel = legacy_panel_id(guild, index) if index is not None else 0
            transcript = number(record['transcriptChannelId']) if record.get('transcriptChannelId') else None
            role_ids = json.dumps([role for role in dict.fromkeys(map(number, roles)) if role != guild])
            retry_after = int(time.time()) + 900
            # Keep local state and claims. Do not classify an existing basic ticket as advanced.
            add('ticket_state.record', 'INSERT OR IGNORE INTO ticket_panel_tickets '
                '(channel_id,guild_id,owner_id,panel_id,number,category_name,support_roles,transcript_id,opened,last_activity,creator_sent,closed,activity_known,retry_after) '
                'SELECT ?,?,?,?,?,?,?,?,?,?,?,?,0,? WHERE NOT EXISTS (SELECT 1 FROM tickets WHERE channel_id=?)',
                (channel, guild, owner, panel, ticket_number, 'Support', role_ids, transcript, opened, activity,
                 int(sent), int(closed), retry_after, channel))
            add('ticket_state.index', 'INSERT OR IGNORE INTO tickets (channel_id,guild_id,owner_id,number,open) '
                'SELECT channel_id,guild_id,owner_id,number,1-closed FROM ticket_panel_tickets WHERE channel_id=? AND guild_id=?',
                (channel, guild))
            add('ticket_state.counter', 'INSERT INTO ticket_panel_settings (guild_id,counter) VALUES (?,?) '
                'ON CONFLICT(guild_id) DO UPDATE SET counter=MAX(ticket_panel_settings.counter,excluded.counter)',
                (guild, ticket_number))
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            reject('ticket_state.invalid')

    for guild, config in mapping(data.get('scraper_cfg', {}), 'scraper_cfg.invalid').items():
        try:
            guild = number(guild)
            enabled = config.get('enabled', False)
            target = number(config['targetChannelId']) if config.get('targetChannelId') else None
            schedule, appearance = config.get('schedule', {}), config.get('embedConfig', {})
            count, millis, randomize = schedule.get('count', 5), schedule.get('intervalMs', 3600000), schedule.get('randomize', True)
            if (type(enabled) is not bool or type(count) is not int or not 1 <= count <= 100 or
                    type(millis) is not int or not 60000 <= millis <= (MAX_ID - int(time.time())) * 1000 or millis % 1000 or
                    type(randomize) is not bool):
                raise ValueError('Invalid scraper schedule.')
            prefix = config.get('renamePrefix', 'liability')
            title, description, footer = (appearance.get(name, '') for name in ('title', 'description', 'footer'))
            colour = appearance.get('color', 0xFFFFFF)
            if (not isinstance(prefix, str) or len(prefix) > 2000 or
                    not all(isinstance(value, str) and len(value) <= 4096 for value in (title, description, footer)) or
                    type(colour) is not int or not 0 <= colour <= 0xFFFFFF):
                raise ValueError('Invalid scraper appearance.')
            if len(description) > 2000 or len(footer) > 500 or len(title) > 1000 or len(prefix) > 70:
                reject('scraper_cfg.appearance_partial')
            sources = config.get('sources', [])
            if not isinstance(sources, list) or len(sources) > 25:
                raise ValueError('Invalid scraper sources.')
            parsed_sources, source_ids = [], set()
            for source in sources:
                try:
                    channel, label = number(source['channelId']), source.get('label', '')
                    if channel == target or channel in source_ids or not isinstance(label, str) or len(label) > 80:
                        raise ValueError('Invalid scraper source.')
                    source_ids.add(channel)
                    parsed_sources.append((guild, channel, 0, label))
                except (ValueError, TypeError, KeyError, AttributeError):
                    reject('scraper_cfg.sources_invalid')
            seconds = millis // 1000
            next_run = int(time.time()) + max(30, seconds // count)
            add('scraper.config', 'INSERT OR IGNORE INTO video_scrapers '
                '(guild_id,enabled,target_id,count,interval,randomize,prefix,title,description,footer,colour,next_run) '
                'SELECT ?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM video_scraper_sources WHERE guild_id=?)',
                (guild, int(enabled), target, count, seconds, int(randomize), prefix, title, description, footer, colour, next_run, guild))
            for source in parsed_sources:
                add('scraper.sources', 'INSERT OR IGNORE INTO video_scraper_sources '
                    '(guild_id,channel_id,operator_id,label) VALUES (?,?,?,?)', source)
            if parsed_sources:
                reject('scraper_cfg.sources_need_verification')
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            reject('scraper_cfg.invalid')

    for guild, cursors in mapping(data.get('scraper_cursor', {}), 'scraper_cursor.invalid').items():
        try:
            guild = number(guild)
            if not isinstance(cursors, dict):
                raise ValueError('Invalid scraper cursors.')
            for channel, cursor in cursors.items():
                try:
                    add('scraper.cursor', 'UPDATE video_scraper_sources SET cursor=?,item_index=1000000 '
                        'WHERE guild_id=? AND channel_id=? AND operator_id=0 AND cursor IS NULL',
                        (number(cursor), guild, number(channel)))
                except (ValueError, TypeError):
                    reject('scraper_cursor.invalid')
        except (ValueError, TypeError):
            reject('scraper_cursor.invalid')

    cases_data = mapping(data.get('cases', {}), 'cases.invalid')
    cases = mapping(cases_data.get('cases', {}), 'cases.records.invalid')
    counters = mapping(cases_data.get('caseCounter', {}), 'cases.counters.invalid')
    max_case = {}
    for guild, counter in counters.items():
        try:
            guild = number(guild)
            if type(counter) is not int or not 0 <= counter <= MAX_ID:
                raise ValueError('Invalid case counter.')
            max_case[guild] = counter
        except (ValueError, TypeError):
            reject('cases.counters.invalid')
    for key, case in cases.items():
        try:
            guild, case_id = str(key).split('-', 1)
            guild, case_id = number(guild), number(case_id)
            if type(case.get('id')) is not int or case['id'] != case_id:
                raise ValueError('Invalid case number.')
            kind = text_value(case['type'], 100)
            user, moderator = number(case['userId']), number(case['modId'])
            reason, created = text_value(case['reason'], 5000), timestamp(case['date'])
            add('cases.records', 'INSERT OR IGNORE INTO moderation_cases '
                '(guild_id,number,kind,user_id,moderator_id,reason,created) VALUES (?,?,?,?,?,?,?)',
                (guild, case_id, kind, user, moderator, reason, created))
            max_case[guild] = max(max_case.get(guild, 0), case_id)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
            reject('cases.records.invalid')
    for guild, count in max_case.items():
        add('cases.counters', 'INSERT INTO moderation_case_counters (guild_id,next_number) VALUES (?,?) '
            'ON CONFLICT(guild_id) DO UPDATE SET next_number=MAX(moderation_case_counters.next_number,excluded.next_number)',
            (guild, count))

    for key, records in mapping(data.get('warns', {}), 'warns.invalid').items():
        try:
            guild, user = str(key).split('-', 1)
            guild, user = number(guild), number(user)
            if not isinstance(records, list):
                raise ValueError('Invalid warnings.')
        except (ValueError, TypeError):
            reject('warns.invalid')
            continue
        occurrences = Counter()
        for record in records:
            if not isinstance(record, dict):
                reject('warns.records.invalid_shape')
                continue
            try:
                reason = text_value(record['reason'], 5000)
            except (ValueError, TypeError, KeyError):
                reject('warns.records.invalid_reason')
                continue
            try:
                created = timestamp(record['date'])
            except (ValueError, TypeError, KeyError, OverflowError, OSError):
                reject('warns.records.invalid_date')
                continue
            try:
                moderator = record.get('modId', record.get('moderatorId', record.get('mod')))
                if type(moderator) is int or (isinstance(moderator, str) and moderator.isdigit()):
                    moderator = number(moderator)
                elif isinstance(moderator, str) and (match := re.fullmatch(r'<@!?(\d+)>', moderator)):
                    moderator = number(match.group(1))
                else:
                    moderator = text_value(moderator, 200)
            except (ValueError, TypeError, OverflowError):
                reject('warns.records.invalid_moderator')
                continue
            try:
                identity = json.dumps([guild, user, moderator, reason, created], ensure_ascii=False, separators=(',', ':'))
                occurrences[identity] += 1
                ordinal = occurrences[identity]
                digest = hashlib.sha256(f'{identity}\0{ordinal}'.encode('utf-8')).digest()
                legacy_id = -1 - (int.from_bytes(digest[:8], 'big') % (2**63 - 1))
                add('warns.records', 'INSERT OR IGNORE INTO warnings '
                    '(id,guild_id,user_id,mod_id,reason,created) '
                    'SELECT ?,?,?,?,?,? WHERE (SELECT COUNT(*) FROM warnings '
                    'WHERE guild_id=? AND user_id=? AND mod_id IS ? AND reason=? AND created=?) < ?',
                    (legacy_id, guild, user, moderator, reason, created,
                     guild, user, moderator, reason, created, ordinal))
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
                reject('warns.records.invalid')

    for guild, members in mapping(data.get('invite_tracker', {}), 'invite_tracker.invalid').items():
        try:
            guild = number(guild)
            if not isinstance(members, dict):
                raise ValueError('Invalid invite records.')
        except (ValueError, TypeError):
            reject('invite_tracker.invalid')
            continue
        for member, record in members.items():
            try:
                member, inviter = number(member), number(record['inviterId'])
                code = text_value(record['code'], 200)
                timestamp(record['joinedAt'])
                add('invite_tracker.stats', 'INSERT INTO invite_stats (guild_id,user_id,joins) '
                    'SELECT ?,?,1 WHERE NOT EXISTS (SELECT 1 FROM invited_by WHERE guild_id=? AND user_id=?) '
                    'ON CONFLICT(guild_id,user_id) DO UPDATE SET joins=joins+1', (guild, inviter, guild, member))
                add('invite_tracker.records', 'INSERT OR IGNORE INTO invited_by '
                    '(guild_id,user_id,inviter_id,code) VALUES (?,?,?,?)',
                    (guild, member, inviter, code))
                reject('invite_tracker.joined_at')
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
                reject('invite_tracker.records.invalid')

    for key, job in mapping(data.get('notify_jobs', {}), 'notify_jobs.invalid').items():
        try:
            job_id = identifier(key)
            if job.get('id', job_id) != job_id:
                raise ValueError('Invalid notification ID.')
            message = text_value(job['message'], 1800)
            hour, minute, active = job['hour'], job['minute'], job.get('active', True)
            if (type(hour) is not int or not 0 <= hour <= 23 or type(minute) is not int or not 0 <= minute <= 59 or
                    type(active) is not bool):
                raise ValueError('Invalid notification schedule.')
            end = job.get('endAt')
            end = timestamp(end) if end else None
            last_date, fires_date = optional_date(job.get('lastSentDate')), optional_date(job.get('firesDate'))
            fires_today = job.get('firesToday') or 0
            if type(fires_today) is not int or not 0 <= fires_today <= 10000:
                raise ValueError('Invalid notification counter.')
            targets = job.get('targets', [])
            if not isinstance(targets, list):
                raise ValueError('Invalid notification targets.')
            parsed_targets, guilds = [], set()
            for target in targets:
                guild = number(target['guildId'])
                if guild in guilds or type(target.get('everSent', False)) is not bool:
                    raise ValueError('Invalid notification target.')
                guilds.add(guild)
                token = text_value(target['webhookToken'], 500)
                if '\x00' in token:
                    raise ValueError('Invalid webhook token.')
                parsed_targets.append((job_id, guild, number(target['channelId']), number(target['webhookId']),
                                       token, int(target.get('everSent', False))))
            add('notify.jobs', 'INSERT OR IGNORE INTO notify_jobs '
                '(id,message,hour,minute,end_at,active,last_date,fires_date,fires_today,mentions) '
                'SELECT ?,?,?,?,?,?,?,?,?,0 WHERE NOT EXISTS (SELECT 1 FROM notify_targets WHERE job_id=?)',
                (job_id, message, hour, minute, end, int(active), last_date, fires_date, fires_today, job_id))
            for target in parsed_targets:
                add('notify.targets', 'INSERT INTO notify_targets (job_id,guild_id,channel_id,webhook_id,token,ever_sent) '
                    'VALUES (?,?,?,?,?,?)', target)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
            reject('notify_jobs.invalid')

    economy = mapping(data.get('economy', {}), 'economy.invalid')
    accounts = {}
    for key, value in economy.items():
        try:
            key = str(key)
            kind, _, uid = key.partition('-')
            if key.isdigit():
                uid, kind = key, 'wallet'
            if kind in ('rob', 'bankrupt'):
                uid = number(uid)
                if type(value) not in (int, float) or not 0 <= value <= 2**53 - 1:
                    raise ValueError('Invalid economy cooldown.')
                add('economy.cooldowns', 'INSERT OR IGNORE INTO economy_cooldowns (user_id,kind,used_at) VALUES (?,?,?)',
                    (uid, kind, int(value / 1000)))
                continue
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
             'confessions', 'fakePerms', 'antinukeConfig', 'filterConfig', 'ketoConfig', 'antiMinorsConfig'}
    for field, values in cfg.items():
        if field not in known:
            if values:
                reject('guild_configs.' + field)
            continue
        values = mapping(values, 'guild_configs.' + field + '.invalid')
        for key, value in values.items():
            try:
                if field == 'antiMinorsConfig':
                    guild = number(key)
                    if not isinstance(value, dict):
                        raise ValueError('Invalid age screening settings.')
                    channels, media, whitelist = value.get('channels', []), value.get('requireAttach', []), value.get('whitelist', [])
                    if not all(isinstance(items, list) for items in (channels, media, whitelist)) or whitelist:
                        raise ValueError('Unsupported age screening settings.')
                    channel_ids = [number(channel) for channel in channels]
                    media_ids = [number(channel) for channel in media]
                    log = number(value['logChannelId']) if value.get('logChannelId') else None
                    role = number(value['modRoleId']) if value.get('modRoleId') else None
                    add('age.config', 'INSERT OR IGNORE INTO age_config (guild_id,log_channel_id,role_id) '
                        'SELECT ?,?,? WHERE NOT EXISTS (SELECT 1 FROM age_channels WHERE guild_id=?) '
                        'AND NOT EXISTS (SELECT 1 FROM required_media_channels WHERE guild_id=?)',
                        (guild, log, role, guild, guild))
                    for channel in channel_ids:
                        add('age.channels', 'INSERT OR IGNORE INTO age_channels (guild_id,channel_id) VALUES (?,?)', (guild, channel))
                    for channel in media_ids:
                        add('age.media', 'INSERT OR IGNORE INTO required_media_channels (channel_id,guild_id) VALUES (?,?)', (channel, guild))
                elif field == 'ketoConfig':
                    guild = number(key)
                    if not isinstance(value, dict):
                        raise ValueError('Invalid keto settings.')
                    enabled, delete, channels = value.get('enabled', False), value.get('deleteOriginal', False), value.get('channelIds')
                    if type(enabled) is not bool or type(delete) is not bool or (channels is not None and not isinstance(channels, list)):
                        raise ValueError('Invalid keto settings.')
                    channel_ids = [number(channel) for channel in channels] if channels is not None else []
                    add('keto.config', 'INSERT OR IGNORE INTO keto_settings (guild_id,enabled,delete_original,restricted) '
                        'SELECT ?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM keto_channels WHERE guild_id=?)',
                        (guild, int(enabled), int(delete), int(channels is not None), guild))
                    for channel in channel_ids:
                        add('keto.channels', 'INSERT OR IGNORE INTO keto_channels (guild_id,channel_id) VALUES (?,?)', (guild, channel))
                elif field == 'autoroles':
                    guild, role = number(key), number(value)
                    if overwrite:
                        add('autoroles', 'DELETE FROM autoroles WHERE guild_id=?', (guild,))
                        upsert('autoroles', 'autoroles', ('guild_id', 'role_id'), (guild, role), ('guild_id', 'role_id'))
                    else:
                        add('autoroles', 'INSERT OR IGNORE INTO autoroles (guild_id,role_id) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM autoroles WHERE guild_id=?)', (guild, role, guild))
                elif field == 'birthdayChannel':
                    upsert('birthday_channels', 'birthday_channels', ('guild_id', 'channel_id'), (number(key), number(value)), ('guild_id',))
                elif field == 'userTimezones':
                    from utils.timezones import normalize_zone
                    try:
                        user_id = number(key)
                    except (ValueError, TypeError):
                        reject('guild_configs.userTimezones.invalid_user')
                        continue
                    try:
                        zone = normalize_zone(value)
                    except (ValueError, TypeError, KeyError):
                        reject('guild_configs.userTimezones.invalid_zone')
                        continue
                    upsert('timezones', 'user_tz', ('user_id', 'zone'), (user_id, zone), ('user_id',))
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
        if key not in ('economy', 'xp', 'birthdays', 'afk', 'highlights', 'guild_configs', 'music_247', 'bot_vc_last',
                       'cases', 'warns', 'invite_tracker', 'notify_jobs', 'scraper_cfg', 'scraper_cursor',
                       'legacy_ticket_panels', 'ticket_state', 'legacy_security', 'legacy_custom_messages') and value:
            reject(key)
    return plan, unsupported


def preview(connection, plan):
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = set()
    for _, statement, _ in plan:
        match = re.match(r'^(?:INSERT(?: OR IGNORE)? INTO|DELETE FROM|UPDATE)\s+([a-zA-Z_][a-zA-Z_0-9]*)', statement)
        if not match:
            raise LegacySchemaError('The import plan contains an unsupported statement.')
        required.add(match.group(1))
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


def execute_plan(connection, plan):
    """Apply a validated plan; keep existing notification jobs and targets intact."""
    applied, conflicts, new_jobs, new_scrapers, new_keto, new_age, new_risk = Counter(), Counter(), set(), set(), set(), set(), set()
    for category, statement, values in plan:
        if category == 'notify.targets' and values[0] not in new_jobs:
            continue
        if category == 'scraper.sources' and values[0] not in new_scrapers:
            continue
        if category == 'keto.channels' and values[0] not in new_keto:
            continue
        if category == 'age.channels' and values[0] not in new_age:
            continue
        if category == 'age.media' and values[1] not in new_age:
            continue
        if category in ('security.risk_role', 'security.risk_exemption') and values[0] not in new_risk:
            continue
        cursor = connection.execute(statement, values)
        if cursor.rowcount > 0:
            applied[category] += cursor.rowcount
        if category == 'notify.jobs':
            if cursor.rowcount:
                new_jobs.add(values[0])
            else:
                conflicts['notify_jobs.existing'] += 1
        elif category == 'scraper.config':
            if cursor.rowcount:
                new_scrapers.add(values[0])
            else:
                conflicts['scraper_cfg.existing'] += 1
        elif category == 'keto.config':
            if cursor.rowcount:
                new_keto.add(values[0])
            else:
                conflicts['guild_configs.ketoConfig'] += 1
        elif category == 'age.config':
            if cursor.rowcount:
                new_age.add(values[0])
            else:
                conflicts['guild_configs.antiMinorsConfig'] += 1
        elif category == 'security.risk_config':
            if cursor.rowcount:
                new_risk.add(values[0])
            else:
                conflicts['guild_configs._generalCfg.riskSettings'] += 1
        elif category == 'perks.messages' and cursor.rowcount == 0:
            conflicts['guild_configs.customMessages'] += 1
        elif category == 'scraper.cursor' and cursor.rowcount == 0:
            conflicts['scraper_cursor.existing_or_missing'] += 1
        elif category in ('cases.records', 'warns.records', 'invite_tracker.records') and cursor.rowcount == 0:
            conflicts[category + '.existing'] += 1
    return applied, conflicts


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
                phase = 'write'
                with connection:
                    inserted, conflicts = execute_plan(connection, plan)
                print('Imported records:', dict(inserted))
                if conflicts:
                    print('Preserved existing records:', dict(conflicts))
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
