import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.agemoderation import AgeModeration, AgeReview
from utils.agecheck import check_age
from utils import db


class AgeModerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = SimpleNamespace(add_view=Mock(), get_cog=Mock(return_value=None))
        self.cog = AgeModeration(self.bot)
        await self.cog.cog_load()

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_age_patterns_and_no_age(self):
        for text in ("I'm 17", '1️⃣7️⃣f', 'age 16', 'F 17'):
            self.assertEqual(check_age(text)[0], 'flag', text)
        for text in ('24 female', '21yo', 'turned 18', '175 cm 25 years old'):
            self.assertIsNone(check_age(text), text)
        self.assertEqual(check_age('hello world')[0], 'no_age')
        self.assertEqual(check_age('250')[0], 'no_age')
        self.assertEqual(check_age('100 🔥')[0], 'no_age')
        self.assertIsNone(check_age('  '))

    async def test_reports_only_for_flagged_posts_and_restores_views(self):
        log = SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=22)))
        guild = SimpleNamespace(id=1, get_channel=lambda channel_id: log, get_role=lambda role_id: None)
        message = SimpleNamespace(guild=guild, channel=SimpleNamespace(id=2), author=SimpleNamespace(id=3),
                                  content='hello world', delete=AsyncMock())
        self.cog.configs[1] = (4, None)
        await self.cog.scan(message)
        log.send.assert_not_awaited()
        message.content = "I'm 17"
        await self.cog.scan(message)
        log.send.assert_awaited_once()
        view = log.send.await_args.kwargs['view']
        self.assertIn('Age report', str(view.to_components()))
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM age_review_messages WHERE message_id=22'))
        restored = AgeModeration(self.bot)
        await restored.cog_load()
        self.bot.add_view.assert_called_once()
        self.assertEqual(self.bot.add_view.call_args.kwargs['message_id'], 22)

    async def test_review_requires_ban_permission(self):
        review = AgeReview(self.cog, 1, 3, report='### Age report\nExample')
        interaction = SimpleNamespace(guild=SimpleNamespace(id=1), user=SimpleNamespace(guild_permissions=discord.Permissions.none()),
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))
        await review.ignore(interaction)
        interaction.response.send_message.assert_awaited_once()
        interaction.response.defer.assert_not_awaited()
        self.assertFalse(review.handled)

    async def test_review_completion_removes_persistent_record_and_keeps_report(self):
        await db.execute('INSERT INTO age_review_messages VALUES (?, ?, ?)', 22, 1, 3)
        review = AgeReview(self.cog, 1, 3, report='### Age report\nExample')
        interaction = SimpleNamespace(guild=SimpleNamespace(id=1), user=SimpleNamespace(guild_permissions=discord.Permissions(ban_members=True)),
                                      message=SimpleNamespace(id=22, edit=AsyncMock()),
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))
        await review.ignore(interaction)
        self.assertTrue(review.handled)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM age_review_messages WHERE message_id=22'))
        self.assertIn('Age report', str(interaction.message.edit.await_args.kwargs['view'].to_components()))
        await review.ignore(interaction)
        interaction.response.send_message.assert_awaited_once()
