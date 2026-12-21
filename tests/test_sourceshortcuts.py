import os
import asyncio
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands
from cogs.sourceshortcuts import SourceShortcuts
from utils import db


class ShortcutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        await db.conn.execute('CREATE TABLE ticket_support (guild_id INTEGER, role_id INTEGER)')
        await db.conn.execute('CREATE TABLE afk (guild_id INTEGER, user_id INTEGER, reason TEXT, created INTEGER)')
        await db.conn.commit()
        self.mod = SimpleNamespace(snipes={2: 'before'}, editsnipes={2: 'edit'})
        self.misc = SimpleNamespace(afk={(1, 5): ('away', 0)}, _afk_versions={(1, 5): object()},
                                    afk_lock=lambda _: asyncio.Lock())
        self.cog = SourceShortcuts(SimpleNamespace(get_cog=lambda name: {'Moderation': self.mod, 'Misc': self.misc}.get(name)))
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=2),
                                   author=SimpleNamespace(roles=[], guild_permissions=discord.Permissions.none()), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_clear_snipe_requires_permission_or_support_role(self):
        with self.assertRaises(commands.MissingPermissions):
            await SourceShortcuts.clearsnipe.callback(self.cog, self.ctx)
        await db.execute('INSERT INTO ticket_support VALUES (?, ?)', 1, 7)
        self.ctx.author.roles = [SimpleNamespace(id=7)]
        await SourceShortcuts.clearsnipe.callback(self.cog, self.ctx)
        self.assertFalse(self.mod.snipes)
        self.assertFalse(self.mod.editsnipes)

    async def test_remove_afk_updates_cache_and_database(self):
        await db.execute('INSERT INTO afk VALUES (?, ?, ?, ?)', 1, 5, 'away', 0)
        await SourceShortcuts.removeafk.callback(self.cog, self.ctx, SimpleNamespace(id=5))
        self.assertNotIn((1, 5), self.misc.afk)
        self.assertNotIn((1, 5), self.misc._afk_versions)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM afk WHERE guild_id=1 AND user_id=5'))

    async def test_selfpurge_only_selects_the_authors_messages(self):
        messages = [SimpleNamespace(author=SimpleNamespace(id=user_id)) for user_id in (1, 2, 1, 2, 1)]
        async def purge(limit, check):
            return [message for message in messages if check(message)]
        self.ctx.author.id = 1
        self.ctx.channel.purge = AsyncMock(side_effect=purge)
        await SourceShortcuts.selfpurge.callback(self.cog, self.ctx, 2)
        check = self.ctx.channel.purge.await_args.kwargs['check']
        self.assertFalse(check(SimpleNamespace(author=SimpleNamespace(id=1))))
        self.assertIn('**2**', str(self.ctx.send.await_args.kwargs['view'].to_components()))
