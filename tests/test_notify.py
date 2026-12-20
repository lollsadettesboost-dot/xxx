import asyncio
import datetime
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.notify import Notify, NotifyPanel, parse_duration
from utils import db


class NotifyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.webhook = SimpleNamespace(send=AsyncMock(), delete=AsyncMock())
        self.channel = SimpleNamespace(id=12)
        self.guild = SimpleNamespace(id=1, get_channel=lambda cid: self.channel if cid == 12 else None)
        async def wait():
            await asyncio.Event().wait()
        self.bot = SimpleNamespace(get_guild=lambda _: self.guild, get_channel=lambda _: self.channel, wait_until_ready=wait)
        self.cog = Notify(self.bot)
        await self.cog.cog_load()
        self.cog.webhook = lambda ident, token: self.webhook
        async with self.cog.transaction():
            await self.cog.conn.execute('INSERT INTO notify_jobs (id,message,hour,minute,active) VALUES (?,?,?,?,?)', ('a1', 'hello', 2, 30, 1))
            await self.cog.conn.execute('INSERT INTO notify_targets VALUES (?,?,?,?,?,?)', ('a1', 1, 12, 44, 'synthetic', 0))

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_dst_repeated_hour_sends_only_once(self):
        first = datetime.datetime(2026, 10, 25, 0, 30, tzinfo=datetime.timezone.utc)
        second = datetime.datetime(2026, 10, 25, 1, 30, tzinfo=datetime.timezone.utc)
        self.assertEqual(await self.cog.fire('a1', 'scheduled', first), ('sent', 1, 0))
        self.assertEqual((await self.cog.fire('a1', 'scheduled', second))[0], 'not_due')
        self.webhook.send.assert_awaited_once()
        self.assertFalse(self.webhook.send.await_args.kwargs['allowed_mentions'].everyone)

    async def test_simultaneous_manual_runs_share_two_fire_daily_limit(self):
        now = datetime.datetime(2026, 9, 1, 10, tzinfo=datetime.timezone.utc)
        results = await asyncio.gather(*(self.cog.fire('a1', 'start', now) for _ in range(5)))
        self.assertEqual(sum(result[0] == 'sent' for result in results), 2)
        self.assertEqual(self.webhook.send.await_count, 2)

    async def test_failed_send_can_be_synced_without_duplicate_to_successful_target(self):
        now = datetime.datetime(2026, 9, 1, 10, tzinfo=datetime.timezone.utc)
        failure = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        self.webhook.send.side_effect = [failure, None]
        self.assertEqual(await self.cog.fire('a1', 'start', now), ('sent', 0, 1))
        self.assertEqual(await self.cog.fire('a1', 'sync', now), ('sent', 1, 0))
        self.assertEqual((await self.cog.fire('a1', 'sync', now))[0], 'no_targets')
        self.assertEqual(self.webhook.send.await_count, 2)

    async def test_start_without_destinations_stays_paused(self):
        async with self.cog.transaction():
            await self.cog.conn.execute('INSERT INTO notify_jobs (id,message,hour,minute) VALUES (?,?,?,?)', ('empty', 'hello', 2, 30))
        self.assertEqual((await self.cog.fire('empty', 'start'))[0], 'no_targets')
        self.assertEqual((await self.cog.job('empty'))[5], 0)

    async def test_mentions_require_explicit_activation(self):
        ctx = SimpleNamespace(send=AsyncMock())
        await Notify.mentions.callback(self.cog, ctx, 'a1', True)
        await self.cog.fire('a1', 'start', datetime.datetime(2026, 9, 1, 10, tzinfo=datetime.timezone.utc))
        self.assertTrue(self.webhook.send.await_args.kwargs['allowed_mentions'].everyone)

    async def test_add_preserves_other_webhooks_and_channel_messages(self):
        self.guild.me = object()
        self.guild.icon = None
        self.guild.name = 'Example'
        self.channel.guild = self.guild
        self.channel.permissions_for = lambda _: SimpleNamespace(view_channel=True, manage_webhooks=True)
        self.channel.create_webhook = AsyncMock(return_value=SimpleNamespace(id=50, token='synthetic-new', delete=AsyncMock()))
        self.channel.webhooks = AsyncMock()
        self.channel.purge = AsyncMock()
        ctx = SimpleNamespace(author=SimpleNamespace(id=5), send=AsyncMock())
        await Notify.add.callback(self.cog, ctx, 'a1', 12)
        self.channel.webhooks.assert_not_awaited()
        self.channel.purge.assert_not_awaited()
        self.channel.create_webhook.assert_awaited_once()

    async def test_panel_lists_jobs_only_for_owner(self):
        self.bot.is_owner = AsyncMock(return_value=True)
        self.guild.name, self.guild.icon = 'Server', None
        author = SimpleNamespace(id=5)
        ctx = SimpleNamespace(guild=self.guild, author=author)
        view = await NotifyPanel(ctx, self.cog).view()
        self.assertIn('a1', str(view.to_components()))
        list_button = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'List')
        response = SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock())
        interaction = SimpleNamespace(user=author, guild_id=1, response=response,
                                      followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(edit=AsyncMock()))
        await list_button.callback(interaction)
        interaction.followup.send.assert_awaited_once()
        interaction.user = SimpleNamespace(id=6)
        await list_button.callback(interaction)
        response.send_message.assert_awaited_once()

    def test_duration_validation(self):
        now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        self.assertEqual(parse_duration('forever', now), None)
        self.assertEqual(parse_duration('7d', now), int(now.timestamp()) + 604800)
        with self.assertRaises(ValueError):
            parse_duration('2026-02-30', now)
