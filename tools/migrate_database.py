"""Move a bot database to its current filename while every bot instance is stopped."""
import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


TARGET = Path('data/liability.db')


def migrate(source: Path):
    data_dir = TARGET.parent.resolve()
    source = source.resolve(strict=True)
    target = data_dir / TARGET.name
    if source.parent != data_dir or source.suffix != '.db' or source == target:
        raise ValueError('Source must be a different .db file in the data directory')
    if target.exists() or target.is_symlink():
        raise FileExistsError('Destination exists; no files were changed')

    temp_name = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix='.database-', suffix='.tmp', dir=data_dir)
        os.close(fd)
        with closing(sqlite3.connect(source.as_uri() + '?mode=rw', uri=True)) as original:
            tables = {row[0] for row in original.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {'guilds', 'user_prefixes', 'premium'} <= tables:
                raise ValueError('Source is not a recognised bot database')
            if original.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal':
                busy, _, _ = original.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if busy:
                    raise RuntimeError('Database is in use; stop every bot instance first')
            with closing(sqlite3.connect(temp_name)) as backup:
                original.backup(backup)
                if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('Backup integrity check failed; source was preserved')
        if any(Path(str(source) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
            raise RuntimeError('Database still has active journal files; stop every bot instance first')
        # Linking fails if a destination appears concurrently, and never replaces it.
        os.link(temp_name, target)
        source.unlink()
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='existing bot database inside data/')
    parser.add_argument('--bot-stopped', action='store_true', help='confirm every bot instance is stopped')
    args = parser.parse_args()
    if not args.bot_stopped:
        parser.error('stop every bot instance and pass --bot-stopped')
    migrate(args.source)
    print('Database migrated successfully.')


if __name__ == '__main__':
    main()
