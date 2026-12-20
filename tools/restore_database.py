"""Restore a database ZIP while every bot instance is stopped."""
import argparse
import os
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from utils import db
from utils.dbrestore import current_database, pending_path, restore_database


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup', help='local ZIP produced by db export or dev backup')
    parser.add_argument('--bot-stopped', action='store_true', help='confirm every bot instance is stopped')
    parser.add_argument('--confirm-replace', action='store_true', help='confirm the current database will be replaced')
    args = parser.parse_args()
    if not args.bot_stopped or not args.confirm_replace:
        parser.error('stop every bot instance; pass --bot-stopped --confirm-replace to replace the database')
    try:
        lock = db.acquire_use_lock(exclusive=True)
    except BlockingIOError:
        parser.error('the bot database is in use; stop every bot instance first')
    try:
        path = restore_database(pending_path(args.backup), current_database(), lock)
        print(f'Database restored. Safety backup: {path}')
    except (ValueError, OSError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        print(f'Restore failed or blocked: {exc}', file=sys.stderr)
        return 1
    finally:
        os.close(lock)
    return 0


if __name__ == '__main__':
    sys.exit(main())
