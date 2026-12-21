import os
import tempfile
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, PropertyMock, patch

from cogs.casebook import CaseBook
from cogs.modstats import ModStats, ModStatsView, StatsActions, StatsModerator, StatsRange
from cogs.moderation import Moderation
from utils import db


class ModStatsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.book = CaseBook(None)
        await self.book.cog_load()
        await db.execute('CREATE TABLE warnings (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, '
                         'user_id INTEGER, mod_id INTEGER, reason TEXT, created INTEGER)')
        self.ctx = NS(guild=NS(id=1, name='Server'), author=NS(id=4, display_name='Author', name='author'),
                      send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_statistics_filter_guild_period_and_moderator(self):
        now = int(time.time())
        await db.execute('INSERT INTO moderation_cases VALUES (?,?,?,?,?,?,?)', 1, 1, 'warn', 5, 4, 'a', now)
        await db.execute('INSERT INTO moderation_cases VALUES (?,?,?,?,?,?,?)', 1, 2, 'ban', 6, 7, 'b', now - 40 * 86400)
        await db.execute('INSERT INTO moderation_cases VALUES (?,?,?,?,?,?,?)', 2, 1, 'kick', 5, 4, 'other', now)
        view = ModStatsView(self.ctx)
        await view.render()
        self.assertIn('1 action', str(view.to_components()))
        self.assertIn('<@4>', str(view.to_components()))
        self.assertNotIn('<@7>', str(view.to_components()))
        self.assertEqual(sum(isinstance(item, StatsRange) for item in view.walk_children()), 1)
        self.assertEqual(sum(isinstance(item, StatsModerator) for item in view.walk_children()), 1)
        view.period = 'all'
        view.moderator = NS(id=7, display_name='Mod')
        await view.render()
        content = str(view.to_components())
        self.assertIn('1 action', content)
        self.assertIn('ban', content)
        self.assertNotIn('kick', content)

    async def test_controls_recheck_identity_and_permission(self):
        view = ModStatsView(self.ctx)
        await view.render()
        interaction = NS(user=NS(id=4), guild_id=1, permissions=NS(moderate_members=False),
                         response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        interaction.permissions.moderate_members = True
        self.assertTrue(await view.interaction_check(interaction))
        interaction.user.id = 9
        self.assertFalse(await view.interaction_check(interaction))

    async def test_period_and_moderator_controls_update_the_view(self):
        await self.book.record(1, 'warn', 5, 4, 'a')
        view = ModStatsView(self.ctx)
        await view.render()
        interaction = NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock())
        select = next(item for item in view.walk_children() if isinstance(item, StatsRange))
        with patch.object(StatsRange, 'values', new_callable=PropertyMock, return_value=['all']):
            await select.callback(interaction)
        self.assertEqual(view.period, 'all')
        self.assertIn('All time', str(view.to_components()))
        actions = next(item for item in view.walk_children() if isinstance(item, StatsActions))
        await actions.callback(interaction)
        self.assertIn('warn', str(view.to_components()))
        select = next(item for item in view.walk_children() if isinstance(item, StatsModerator))
        with patch.object(StatsModerator, 'values', new_callable=PropertyMock,
                          return_value=[NS(id=4, display_name='Author')]):
            await select.callback(interaction)
        self.assertEqual(view.moderator.id, 4)
        self.assertIn('warn', str(view.to_components()))
        self.assertEqual(interaction.edit_original_response.await_count, 3)

    async def test_modhistory_uses_moderator_not_target(self):
        await self.book.record(1, 'warn', 5, 4, 'handled by author')
        await self.book.record(1, 'ban', 4, 7, 'handled by another moderator')
        await CaseBook.modhistory.callback(self.book, self.ctx, NS(id=4, display_name='Author'))
        payload = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('handled by author', payload)
        self.assertNotIn('handled by another moderator', payload)

    async def test_slowmode_without_duration_does_not_change_channel(self):
        self.ctx.channel = NS(edit=AsyncMock())
        await Moderation.slowmode.callback(Moderation(None), self.ctx)
        self.ctx.channel.edit.assert_not_awaited()
        self.assertIn('specify a duration', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_warnings_default_to_author(self):
        await Moderation.warnings.callback(Moderation(None), self.ctx)
        self.assertIn('author', str(self.ctx.send.await_args.kwargs['view'].to_components()))
