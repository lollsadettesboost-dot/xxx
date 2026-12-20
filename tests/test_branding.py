import os
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.events import welcome_view, small_server_view
from utils.banners import _names
from utils.branding import update_identity
from utils import db
from tools.migrate_database import migrate


class BrandingTests(unittest.IsolatedAsyncioTestCase):
    async def test_updates_bot_username_and_legacy_server_nicknames(self):
        user = SimpleNamespace(name='Old', edit=AsyncMock())
        legacy = SimpleNamespace(nick='Old Music', edit=AsyncMock())
        custom = SimpleNamespace(nick='My custom bot', edit=AsyncMock())
        bot = SimpleNamespace(user=user, guilds=[SimpleNamespace(id=1, me=legacy), SimpleNamespace(id=2, me=custom)])
        await update_identity(bot)
        user.edit.assert_awaited_once_with(username='liability')
        legacy.edit.assert_awaited_once_with(nick='liability Music', reason='Update bot name to liability')
        custom.edit.assert_not_awaited()

    async def test_identity_update_handles_discord_errors_and_long_nicknames(self):
        response = SimpleNamespace(status=403, reason='Forbidden')
        user = SimpleNamespace(name='Old', edit=AsyncMock(side_effect=discord.HTTPException(response, 'denied')))
        long_nick = SimpleNamespace(nick='Old' + 'x' * 29, edit=AsyncMock())
        normal = SimpleNamespace(nick='OLD', edit=AsyncMock())
        bot = SimpleNamespace(user=user, guilds=[SimpleNamespace(id=1, me=long_nick), SimpleNamespace(id=2, me=normal)])
        with self.assertLogs('utils.branding', level='WARNING'):
            await update_identity(bot)
        long_nick.edit.assert_not_awaited()
        normal.edit.assert_awaited_once_with(nick='liability', reason='Update bot name to liability')

    async def test_existing_new_identity_is_not_edited(self):
        user = SimpleNamespace(name='liability', edit=AsyncMock())
        member = SimpleNamespace(nick='liability', edit=AsyncMock())
        await update_identity(SimpleNamespace(user=user, guilds=[SimpleNamespace(id=1, me=member)]))
        user.edit.assert_not_awaited()
        member.edit.assert_not_awaited()

    async def test_existing_database_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            try:
                os.chdir(directory)
                os.mkdir('data')
                with closing(sqlite3.connect('data/previous.db')) as conn, conn:
                    conn.executescript(db.SCHEMA)
                    conn.execute("INSERT INTO guilds VALUES (42, '!')")
                await db.init()
                self.assertEqual(await db.get_prefix(42), '!')
                await db.conn.close()
                db.conn = None
                migrate(Path('data/previous.db'))
                self.assertFalse(os.path.exists('data/previous.db'))
                await db.init()
                self.assertEqual(await db.get_prefix(42), '!')
                self.assertEqual(db.DB_PATH, db.DEFAULT_DB_PATH)
            finally:
                if db.conn:
                    await db.conn.close()
                    db.conn = None
                os.chdir(previous)

    async def test_welcome_views_use_liability_banner_and_prefix_help(self):
        bot = SimpleNamespace(user=SimpleNamespace(name='liability'))
        guild = SimpleNamespace(name='example')
        welcome = welcome_view(bot, guild)
        self.assertEqual(_names(welcome), ['liability'])
        self.assertEqual(_names(small_server_view(bot)), ['liability'])
        self.assertNotIn('/help', str(welcome.to_components()))


if __name__ == '__main__':
    unittest.main()
