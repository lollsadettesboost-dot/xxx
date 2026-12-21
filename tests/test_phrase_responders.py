import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.automation import Automation
from utils import db


class PhraseResponderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = Automation(SimpleNamespace())
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=123), send=AsyncMock())

    async def asyncTearDown(self):
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    def message(self, content):
        return SimpleNamespace(guild=SimpleNamespace(id=123), author=SimpleNamespace(bot=False), content=content,
                               channel=SimpleNamespace(id=456, send=AsyncMock()), add_reaction=AsyncMock())

    def assert_card(self, message, content):
        card = message.channel.send.await_args.kwargs['view'].to_components()[0]
        self.assertIsNone(card['accent_color'])
        self.assertEqual(card['components'][0]['content'], content)

    async def test_substring_response_persists_and_is_removed(self):
        await Automation.phrase_add.callback(self.cog, self.ctx, spec='hello there | hi | friend')
        restored = Automation(SimpleNamespace())
        await restored.cog_load()
        message = self.message('Well, HELLO THERE!')
        await restored.on_message(message)
        self.assert_card(message, 'hi | friend')
        self.assertFalse(message.channel.send.await_args.kwargs['allowed_mentions'].everyone)
        await Automation.phrase_remove.callback(restored, self.ctx, trigger='HELLO THERE')
        self.assertEqual(await db.fetchall('SELECT * FROM phrase_responders'), [])
        self.assertNotIn('hello there', restored.phrase_responders[123])

    async def test_exact_matching_and_existing_responder_take_precedence(self):
        await Automation.phrase_add.callback(self.cog, self.ctx, spec='--exact hello | phrase')
        wrong = self.message('hello there')
        await self.cog.on_message(wrong)
        wrong.channel.send.assert_not_awaited()
        exact = self.message('HELLO')
        await self.cog.on_message(exact)
        self.assert_card(exact, 'phrase')
        self.cog.responders[123] = {'hello': ('existing', 10)}
        overlap = self.message('hello')
        await self.cog.on_message(overlap)
        overlap.channel.send.assert_awaited_once()
        self.assert_card(overlap, 'existing')
        self.assertEqual(overlap.channel.send.await_args.kwargs['delete_after'], 10)
        self.assertFalse(overlap.channel.send.await_args.kwargs['allowed_mentions'].roles)

    async def test_invalid_trigger_uses_existing_help_and_has_permission_checks(self):
        with patch('cogs.automation.show_usage', new_callable=AsyncMock) as usage:
            await Automation.phrase_add.callback(self.cog, self.ctx, spec='| response')
            usage.assert_awaited_once_with(self.ctx)
        self.assertTrue(Automation.phrase_add.checks)
        self.assertTrue(Automation.phrase_remove.checks)
        self.assertTrue(Automation.phrase_list.checks)
        self.assertEqual(await db.fetchall('SELECT * FROM phrase_responders'), [])
