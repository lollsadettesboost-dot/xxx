import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.moderation import Moderation
from utils.commandroutes import source_route


class SourceRouteTests(unittest.TestCase):
    def test_ambiguous_shortcuts_use_arguments_without_changing_existing_commands(self):
        cases = [
            ('pin', '123456789012345678', 'pinmessage'),
            ('pin', 'cats', None),
            ('rr', '123456789012345678 ⭐ <@&123>', 'reactionrole'),
            ('rr', '<@123> <@&456>', None),
            ('rr', '123456789012345678 Moderator Team', None),
            ('ar', 'add hello | world', 'autorespond'),
            ('ar', '<@123> <@&456>', None),
            ('ar', 'add <@&456>', None),
            ('clear', '10', 'purge'),
            ('clear', '', None),
            ('leave', 'server', 'leaveguild'),
            ('leave', '', None),
        ]
        for name, args, expected in cases:
            with self.subTest(name=name, arguments=args):
                self.assertEqual(source_route(name, args), expected)


class PurgeFilterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cog = Moderation(SimpleNamespace())
        self.messages = [
            SimpleNamespace(id=1, author=SimpleNamespace(id=11, bot=True), content='hello https://example.com', attachments=[], embeds=[], mentions=[]),
            SimpleNamespace(id=2, author=SimpleNamespace(id=12, bot=False), content='hello world', attachments=[object()], embeds=[], mentions=[]),
            SimpleNamespace(id=3, author=SimpleNamespace(id=12, bot=False), content='goodbye', attachments=[], embeds=[], mentions=[object()]),
        ]
        async def purge(*, limit, check):
            return [message for message in self.messages if check(message)]
        self.ctx = SimpleNamespace(message=SimpleNamespace(id=99, delete=AsyncMock()),
                                   channel=SimpleNamespace(purge=AsyncMock(side_effect=purge)), send=AsyncMock())

    async def test_filtered_purge_deletes_only_matching_messages_and_respects_limit(self):
        await Moderation.purge.callback(self.cog, self.ctx, spec='humans 1')
        check = self.ctx.channel.purge.await_args.kwargs['check']
        self.assertEqual(self.ctx.channel.purge.await_args.kwargs['limit'], 100)
        self.assertIn('1', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(check(self.messages[0]))

    async def test_user_filter_scans_all_history(self):
        with patch.object(discord.ext.commands.UserConverter, 'convert', new=AsyncMock(return_value=SimpleNamespace(id=12))):
            await Moderation.purge.callback(self.cog, self.ctx, spec='user 12')
        self.assertIsNone(self.ctx.channel.purge.await_args.kwargs['limit'])
        self.assertIn('2', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_invalid_filter_never_deletes(self):
        await Moderation.purge.callback(self.cog, self.ctx, spec='bots 999')
        self.ctx.channel.purge.assert_not_awaited()
        self.ctx.message.delete.assert_not_awaited()
