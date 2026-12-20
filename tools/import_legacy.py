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
             'pingOnJoinConfig', 'levelingEnabled'}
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
                    for item in value:
                        try:
                            trigger = text_value(item['trigger'], 200).strip().lower()
                            response = text_value(item['response'], 1900)
                            upsert('responders', 'phrase_responders', ('guild_id', 'trigger', 'response', 'exact'),
                                   (guild, trigger, response, int(bool(item.get('exact')))), ('guild_id', 'trigger'))
                        except (KeyError, TypeError, ValueError):
                            reject('guild_configs.autoResponders.invalid')
            except (ValueError, TypeError, KeyError, OverflowError):
                reject('guild_configs.' + field + '.invalid')

    for key, value in data.items():
        if key not in ('economy', 'xp', 'birthdays', 'afk', 'highlights', 'guild_configs') and value:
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
