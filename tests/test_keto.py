import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.automod import Automod
from cogs.keto import Keto
from utils import db


class KetoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.external = SimpleNamespace(get_object=AsyncMock())
        self.bot = SimpleNamespace(get_context=AsyncMock(return_value=SimpleNamespace(command=None)),
                                   get_cog=lambda name: self.external if name == 'ExternalTools' else None)
        self.cog = Keto(self.bot)
        await self.cog.cog_load()
        await self.cog.set_field(1, 'enabled', True)
        self.message = SimpleNamespace(id=1, guild=SimpleNamespace(id=1, filesize_limit=8_000_000),
                                       channel=SimpleNamespace(id=2, send=AsyncMock()), author=SimpleNamespace(display_name='Author'),
                                       content='https://x.com/example/status/123', delete=AsyncMock(), edit=AsyncMock())
        self.cog.fetch_metadata = AsyncMock(return_value={'author': 'Creator', 'text': 'Text', 'author_url': 'https://x.com/example', 'platform': 'twitter'})

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_reposts_once_without_passing_an_empty_file(self):
        await asyncio.gather(self.cog.on_message(self.message), self.cog.on_message(self.message))
        self.message.channel.send.assert_awaited_once()
        self.assertNotIn('file', self.message.channel.send.await_args.kwargs)
        self.assertFalse(self.message.channel.send.await_args.kwargs['allowed_mentions'].everyone)
        self.message.edit.assert_awaited_once_with(suppress=True)

    async def test_failed_repost_never_deletes_original(self):
        await self.cog.set_field(1, 'delete', True)
        self.message.channel.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        self.assertFalse(await self.cog.on_message(self.message))
        self.message.delete.assert_not_awaited()

    async def test_empty_restricted_channel_set_does_not_enable_all_channels(self):
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())
        channel = SimpleNamespace(id=2, mention='<#2>')
        await Keto.channel.callback(self.cog, ctx, channel)
        await Keto.channel.callback(self.cog, ctx, channel)
        self.assertTrue(self.cog.get_config(1)['restricted'])
        self.assertFalse(await self.cog.on_message(self.message))
        self.cog.fetch_metadata.assert_not_awaited()

    async def test_tiktok_without_video_does_not_treat_homepage_as_video(self):
        self.external.get_object.return_value = {'data': {'author': {'unique_id': 'author'}}}
        result = await Keto.fetch_metadata(self.cog, 'https://www.tiktok.com/@author/video/123')
        self.assertIsNone(result['video'])

    async def test_off_waits_for_inflight_fetch_and_prevents_send(self):
        entered, release, disabled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def fetch(link):
            entered.set()
            await release.wait()
            return {'author': 'Creator', 'text': 'Text', 'platform': 'twitter'}
        self.cog.fetch_metadata = fetch
        old_set = self.cog.set_field
        async def set_field(gid, field, value):
            await old_set(gid, field, value)
            if field == 'enabled' and not value:
                disabled.set()
        self.cog.set_field = set_field
        message_task = asyncio.create_task(self.cog.on_message(self.message))
        await entered.wait()
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())
        off_task = asyncio.create_task(Keto.off.callback(self.cog, ctx))
        await disabled.wait()
        release.set()
        await asyncio.gather(message_task, off_task)
        self.message.channel.send.assert_not_awaited()

    async def test_moderation_runs_before_social_reposting(self):
        channel_rules = SimpleNamespace(on_message=AsyncMock(return_value=True))
        keto = SimpleNamespace(on_message=AsyncMock())
        automod = Automod(SimpleNamespace(get_cog=lambda name: {'ChannelRules': channel_rules, 'Keto': keto}.get(name)))
        automod.scan_existing = AsyncMock(return_value=False)
        author = Mock(spec=discord.Member)
        author.bot = False
        await automod.on_message(SimpleNamespace(guild=SimpleNamespace(id=1), author=author))
        keto.on_message.assert_not_awaited()
