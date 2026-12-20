"""Validate and restore the bot's SQLite database from its private backup ZIP."""
import os
import fcntl
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path

MAX_ARCHIVE = 24 * 1024 * 1024
MAX_DATABASE = 512 * 1024 * 1024


def current_database():
    from utils import db
    others = db._other_bot_databases()
    target = Path(db.DEFAULT_DB_PATH)
    if len(others) > 1 or (others and target.exists()):
        raise ValueError('Multiple bot databases exist; reconcile them first.')
    target = others[0] if others else target
    if target.is_symlink() or not target.is_file():
        raise ValueError('The current bot database was not found as a regular file.')
    target = target.resolve(strict=True)
    if target.parent != Path('data').resolve():
        raise ValueError('The bot database must be in the data directory.')
    return target


def schema(connection):
    return list(connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_master "
                                   "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"))


def inspect_database(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('The backup database did not pass its integrity check.')
        structures = schema(connection)
        tables = {name for kind, name, _, _ in structures if kind == 'table'}
        if not {'guilds', 'user_prefixes', 'premium'} <= tables:
            raise ValueError('The archive does not contain a recognized bot database.')
        return structures


def extract_checked(archive, target):
    """Extract exactly the matching database, validate integrity and schema, return a temp path."""
    archive = Path(archive)
    if not archive.is_file() or archive.stat().st_size > MAX_ARCHIVE:
        raise ValueError('Choose a database backup ZIP up to 24 MB.')
    temp_name = None
    try:
        with zipfile.ZipFile(archive) as source:
            matching = [item for item in source.infolist() if item.filename == target.name and not item.is_dir()]
            if len(matching) != 1 or matching[0].file_size > MAX_DATABASE or matching[0].flag_bits & 1:
                raise ValueError('The ZIP must contain one unencrypted matching bot database up to 512 MB.')
            fd, temp_name = tempfile.mkstemp(prefix='.restore-', suffix='.tmp', dir=target.parent)
            with os.fdopen(fd, 'wb') as out, source.open(matching[0]) as inp:
                total = 0
                while True:
                    chunk = inp.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_DATABASE:
                        raise ValueError('The expanded database is too large.')
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
        if inspect_database(temp_name) != inspect_database(target):
            raise ValueError('The backup schema differs from the running bot database; migrate it before restoring.')
        return Path(temp_name)
    except BaseException:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)
        raise


def finish_stopped_wal(target):
    """Checkpoint a stopped WAL database without deleting journal files ourselves."""
    try:
        with closing(sqlite3.connect(Path(target).resolve().as_uri() + '?mode=rw', uri=True, timeout=0)) as connection:
            mode = connection.execute('PRAGMA journal_mode').fetchone()[0].lower()
            if mode == 'wal':
                busy, _, _ = connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if busy or connection.execute('PRAGMA journal_mode=DELETE').fetchone()[0].lower() != 'delete':
                    raise ValueError('Database journal files are still present; stop every bot instance.')
    except sqlite3.OperationalError as exc:
        if getattr(exc, 'sqlite_errorcode', 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise ValueError('Database journal files are still present; stop every bot instance.') from exc
        raise


def restore_database(archive, target, lock_fd):
    """Replace a stopped database atomically after saving a consistent safety copy."""
    held, expected = os.fstat(lock_fd), os.stat('data/.database-use.lock')
    if (held.st_dev, held.st_ino) != (expected.st_dev, expected.st_ino):
        raise ValueError('The database maintenance lock is required.')
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    target = Path(target)
    candidate = extract_checked(archive, target)
    try:
        directory = Path('data/restore-safety')
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        safety = directory / f'database-{time.time_ns()}.db'
        fd = os.open(safety, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with closing(sqlite3.connect(target.resolve().as_uri() + '?mode=ro', uri=True)) as original, \
                 closing(sqlite3.connect(safety)) as out:
                original.backup(out)
                if out.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('The safety database did not pass its integrity check.')
            safety_fd = os.open(safety, os.O_RDONLY)
            try:
                os.fsync(safety_fd)
            finally:
                os.close(safety_fd)
            safety_dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(safety_dir_fd)
            finally:
                os.close(safety_dir_fd)
        except BaseException:
            safety.unlink(missing_ok=True)
            raise
        finish_stopped_wal(target)
        if any(Path(str(target) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
            raise ValueError('Database journal files are still present; stop every bot instance.')
        os.replace(candidate, target)
        try:
            directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError as exc:
            raise RuntimeError(f'Database was replaced, but directory sync failed; inspect it before retrying. Safety backup: {safety}.') from exc
        return safety
    finally:
        candidate.unlink(missing_ok=True)


def pending_path(value):
    """Restrict maintenance to bot-staged backups or user-owned local ZIP paths."""
    path = Path(value)
    if not path.is_file() or path.suffix.lower() != '.zip':
        raise ValueError('Choose a local backup ZIP.')
    return path.resolve(strict=True)
