import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from cogs.roleplay import Roleplay
from cogs.sourceroleplay import SourceRoleplay
from utils import db, emojis
from utils.roleplay_response import ordinal, prepare_counts, response_view


class SourceRoleplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        await prepare_counts()

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_gif_and_fallback_send_one_response(self):
        response = SimpleNamespace(status=200, json=AsyncMock(return_value={'results': [{'url': 'https://example.com/a.gif'}]}))
        # Async context manager methods are looked up on the type.
        class Request:
            async def __aenter__(self):
                return response
            async def __aexit__(self, *args):
                return False
        cog = SourceRoleplay(SimpleNamespace(get_command=lambda name: object()))
        cog.session = SimpleNamespace(get=Mock(return_value=Request()))
        ctx = SimpleNamespace(author=SimpleNamespace(display_name='Alice'), send=AsyncMock(), guild=SimpleNamespace(), channel=SimpleNamespace(is_nsfw=lambda: False))
        await cog.action(ctx, 'highfive', None)
        ctx.send.assert_awaited_once()
        card = ctx.send.await_args.kwargs['view'].to_components()[0]
        self.assertIsNone(card['accent_color'])
        self.assertIn('https://example.com/a.gif', str(card))
        response.status = 404
        ctx.send.reset_mock()
        await cog.action(ctx, 'highfive', None)
        ctx.send.assert_awaited_once()
        card = ctx.send.await_args.kwargs['view'].to_components()[0]
        self.assertIsNone(card['accent_color'])
        self.assertIn('high fives', str(card))

    async def test_core_actions_show_neutral_card_with_gif_and_target(self):
        self.enterContext(patch.multiple(emojis, UI_ROLEPLAY_BACK='<:liability_ui_roleplay_back:100000000000000010>',
                                         UI_ROLEPLAY_DENIED='<:liability_ui_roleplay_denied:100000000000000011>'))
        response = SimpleNamespace(json=AsyncMock(return_value={'url': 'https://example.com/a.gif'}))
        class Request:
            async def __aenter__(self):
                return response
            async def __aexit__(self, *args):
                return False
        cog = Roleplay(SimpleNamespace(add_command=Mock()))
        cog.session = SimpleNamespace(get=Mock(return_value=Request()))
        author, target = SimpleNamespace(id=1, display_name='Alice'), SimpleNamespace(id=2, display_name='Bob')
        ctx = SimpleNamespace(author=author, guild=SimpleNamespace(id=3), send=AsyncMock())
        for name in ('kiss', 'slap'):
            await cog.act(ctx, name, target)
            card = ctx.send.await_args.kwargs['view'].to_components()[0]
            self.assertIsNone(card['accent_color'])
            self.assertIn('**Alice**', str(card))
            self.assertIn('**Bob**', str(card))
            self.assertIn('https://example.com/a.gif', str(card))
            self.assertIn('1st', str(card))
            self.assertIn(f'rpback:3:{name}:1:2', str(card))

    async def test_back_button_only_allows_target_and_tracks_each_direction(self):
        self.enterContext(patch.multiple(emojis, UI_ROLEPLAY_BACK='<:liability_ui_roleplay_back:100000000000000010>',
                                         UI_ROLEPLAY_DENIED='<:liability_ui_roleplay_denied:100000000000000011>'))
        response = SimpleNamespace(json=AsyncMock(return_value={'url': 'https://example.com/a.gif'}))
        class Request:
            async def __aenter__(self):
                return response
            async def __aexit__(self, *args):
                return False
        alice = SimpleNamespace(id=1, display_name='Alice')
        bob = SimpleNamespace(id=2, display_name='Bob')
        guild = SimpleNamespace(id=3, get_member=lambda ident: {1: alice, 2: bob}.get(ident))
        cog = Roleplay(SimpleNamespace(add_command=Mock(), get_cog=lambda _: None))
        cog.session = SimpleNamespace(get=Mock(return_value=Request()))
        ctx = SimpleNamespace(author=alice, guild=guild, send=AsyncMock())
        await cog.act(ctx, 'kiss', bob)
        await cog.act(ctx, 'kiss', bob)
        card = ctx.send.await_args.kwargs['view'].to_components()[0]['components']
        self.assertEqual(card[0]['content'], '-# **Alice** kissed **Bob** for the **2nd** time')
        self.assertEqual(card[-1]['components'][0]['emoji']['id'], 100000000000000010)
        interaction = SimpleNamespace(type=discord.InteractionType.component, guild=guild, user=alice, channel=SimpleNamespace(),
                                      data={'custom_id': 'rpback:3:kiss:1:2'},
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        await cog.on_interaction(interaction)
        refusal = interaction.response.send_message.await_args.kwargs
        self.assertTrue(refusal['ephemeral'])
        self.assertFalse(refusal['allowed_mentions'].users)
        self.assertIn('<:liability_ui_roleplay_denied:100000000000000011> · <@1> · Only <@2> can use these buttons.',
                      str(refusal['view'].to_components()))
        interaction.response.defer.assert_not_awaited()
        self.assertEqual(await db.fetchone('SELECT count FROM roleplay_counts WHERE guild_id=? AND action=? AND actor_id=? AND target_id=?', 3, 'kiss', 1, 2), (2,))
        interaction.user = bob
        await cog.on_interaction(interaction)
        self.assertIn('1st', str(interaction.followup.send.await_args.kwargs['view'].to_components()))
        self.assertEqual(await db.fetchone('SELECT count FROM roleplay_counts WHERE guild_id=? AND action=? AND actor_id=? AND target_id=?', 3, 'kiss', 2, 1), (1,))
        self.assertEqual((ordinal(11), ordinal(12), ordinal(13), ordinal(21)), ('11th', '12th', '13th', '21st'))

    async def test_action_counts_are_atomic_and_scoped_per_server(self):
        actor, target = SimpleNamespace(id=1), SimpleNamespace(id=2)
        ctx = SimpleNamespace(author=actor, guild=SimpleNamespace(id=3))
        await asyncio.gather(*(response_view(ctx, 'hug', target, 'Hug') for _ in range(8)))
        self.assertEqual(await db.fetchone('SELECT count FROM roleplay_counts WHERE guild_id=? AND action=? AND actor_id=? AND target_id=?', 3, 'hug', 1, 2), (8,))
        ctx.guild.id = 4
        view = await response_view(ctx, 'hug', target, 'Hug')
        self.assertIn('1st', str(view.to_components()))

    async def test_age_restricted_action_is_not_fetched_in_public_channel(self):
        cog = SourceRoleplay(SimpleNamespace(get_command=lambda name: object()))
        cog.session = SimpleNamespace(get=Mock())
        ctx = SimpleNamespace(author=SimpleNamespace(display_name='Alice'), send=AsyncMock(), guild=SimpleNamespace(), channel=SimpleNamespace(is_nsfw=lambda: False))
        await cog.action(ctx, 'sex', None)
        cog.session.get.assert_not_called()
        ctx.send.assert_awaited_once()
