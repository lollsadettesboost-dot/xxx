import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import wavelink
from aiohttp import web

from cogs.music import Music
from utils import db


class StayVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_directory = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.ready = asyncio.Event()
        self.bot = SimpleNamespace(wait_until_ready=self.ready.wait, get_guild=Mock(),
                                   user=SimpleNamespace(id=42))
        self.guild = SimpleNamespace(id=1, voice_client=None, me=SimpleNamespace(voice=None),
                                     change_voice_state=AsyncMock())
        self.allow = SimpleNamespace(view_channel=True, connect=True)
        self.channel = SimpleNamespace(id=123456789012345678, type=discord.ChannelType.voice,
                                       name='General', mention='<#123456789012345678>',
                                       permissions_for=Mock(return_value=self.allow))
        self.guild.channels = [self.channel]
        self.guild.get_channel = lambda channel_id: self.channel if channel_id == self.channel.id else None
        self.bot.get_guild.return_value = self.guild
        self.author = SimpleNamespace(id=2, voice=SimpleNamespace(channel=self.channel))
        self.ctx = SimpleNamespace(guild=self.guild, author=self.author, send=AsyncMock())
        self.cog = Music(self.bot)
        self.cog.connect_node = AsyncMock()
        await self.cog.cog_load()
        self.delay = patch('cogs.music.STAY_RETURN_DELAY', 0)
        self.delay.start()

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        self.delay.stop()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old_directory)
        self.directory.cleanup()

    async def run_return(self):
        task = self.cog._stay_returns[self.guild.id]
        await task
        await asyncio.sleep(0)

    async def test_enable_persists_and_joins_without_music_player(self):
        with patch('cogs.music.wavelink.Pool.connect', new=AsyncMock()) as connect:
            await Music.stay.callback(self.cog, self.ctx, target='on')
        connect.assert_not_awaited()
        self.guild.change_voice_state.assert_awaited_once_with(channel=self.channel, self_deaf=True)
        self.assertEqual(await db.fetchone('SELECT stay,stay_channel FROM music_settings WHERE guild_id=?', 1),
                         (1, self.channel.id))
        self.assertIn('enabled', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_restore_and_return_after_move_without_lavalink(self):
        await Music.stay.callback(self.cog, self.ctx, target='on')
        self.guild.change_voice_state.reset_mock()
        self.cog.settings.clear()
        for guild_id, style, stay, channel_id, fair in await db.fetchall('SELECT * FROM music_settings'):
            self.cog.settings[guild_id] = {'style': style, 'stay': bool(stay), 'stay_channel': channel_id, 'fair': bool(fair)}
        self.ready.set()
        await self.cog._stay_task
        await self.run_return()
        self.guild.change_voice_state.assert_awaited_once_with(channel=self.channel, self_deaf=True)
        self.guild.change_voice_state.reset_mock()
        other = SimpleNamespace(id=999)
        member = SimpleNamespace(id=42, guild=self.guild)
        await self.cog.on_voice_state_update(member, SimpleNamespace(channel=self.channel), SimpleNamespace(channel=other))
        await self.run_return()
        self.guild.change_voice_state.assert_awaited_once_with(channel=self.channel, self_deaf=True)

    async def test_off_leaves_voice_only_and_cancels_return(self):
        await Music.stay.callback(self.cog, self.ctx, target='on')
        self.guild.me.voice = SimpleNamespace(channel=self.channel)
        self.guild.change_voice_state.reset_mock()
        self.cog.schedule_stay_return(self.guild)
        await Music.stay.callback(self.cog, self.ctx, target='off')
        await asyncio.sleep(0)
        self.guild.change_voice_state.assert_awaited_once_with(channel=None)
        self.assertFalse(self.cog.st(1)['stay'])
        self.assertEqual(await db.fetchone('SELECT stay,stay_channel FROM music_settings WHERE guild_id=?', 1), (0, None))

    async def test_active_player_is_preserved_when_disabling(self):
        player = SimpleNamespace(inactive_timeout=300)
        self.guild.voice_client = player
        self.guild.me.voice = SimpleNamespace(channel=self.channel)
        await Music.stay.callback(self.cog, self.ctx, target='on')
        self.assertIsNone(player.inactive_timeout)
        await Music.stay.callback(self.cog, self.ctx, target='off')
        self.assertEqual(player.inactive_timeout, 300)
        self.guild.change_voice_state.assert_not_awaited()

    async def test_channel_permissions_and_status(self):
        await Music.stay.callback(self.cog, self.ctx)
        self.assertIn('No 24/7 voice channel is set', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.guild.change_voice_state.assert_not_awaited()
        self.channel.permissions_for.side_effect = lambda member: self.allow if member is self.guild.me else SimpleNamespace(view_channel=False, connect=False)
        await Music.stay.callback(self.cog, self.ctx, target=str(self.channel.id))
        self.guild.change_voice_state.assert_not_awaited()
        self.assertFalse(self.cog.st(1)['stay'])
        self.channel.permissions_for.side_effect = None
        await Music.stay.callback(self.cog, self.ctx, target=self.channel.mention)
        self.guild.change_voice_state.assert_awaited_once_with(channel=self.channel, self_deaf=True)
        await Music.stay.callback(self.cog, self.ctx, target='status')
        self.assertIn(str(self.channel.id), str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_unavailable_channel_is_not_retried(self):
        self.cog.st(1).update(stay=True, stay_channel=self.channel.id)
        self.channel.permissions_for.return_value = SimpleNamespace(view_channel=True, connect=False)
        self.cog.schedule_stay_return(self.guild)
        await self.run_return()
        self.guild.change_voice_state.assert_not_awaited()
        self.assertFalse(self.cog._stay_returns)

    async def test_failed_voice_request_keeps_setting_without_retrying(self):
        self.guild.change_voice_state.side_effect = OSError('gateway unavailable')
        await Music.stay.callback(self.cog, self.ctx, target='on')
        await asyncio.sleep(0)
        self.guild.change_voice_state.assert_awaited_once()
        self.assertTrue(self.cog.st(1)['stay'])
        self.assertIn('could not join', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(self.cog._stay_returns)


class MusicConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_working_music_server_connects_and_closes_cleanly(self):
        ready = asyncio.Event()
        async def websocket(request):
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await socket.send_json({'op': 'ready', 'resumed': False, 'sessionId': 'test-session'})
            async for _ in socket:
                pass
            return socket
        async def session(request):
            return web.json_response({'resuming': True, 'timeout': 60})
        async def info(request):
            return web.json_response({'sourceManagers': []})
        app = web.Application()
        app.router.add_get('/v4/websocket', websocket)
        app.router.add_patch('/v4/sessions/test-session', session)
        app.router.add_get('/v4/info', info)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        def dispatch(name, *args):
            if name == 'wavelink_node_ready':
                ready.set()
        bot = SimpleNamespace(wait_until_ready=AsyncMock(), user=SimpleNamespace(id=42), dispatch=dispatch)
        cog = Music(bot)
        try:
            with patch('cogs.music.LAVALINK_URI', f'http://127.0.0.1:{port}'), patch('cogs.music.LAVALINK_PASSWORD', 'valid'):
                await cog.connect_node()
                await asyncio.wait_for(ready.wait(), 2)
            self.assertIs(cog._node.status, wavelink.NodeStatus.CONNECTED)
            self.assertFalse(cog._node_session.closed)
        finally:
            await cog.cog_unload()
            await runner.cleanup()
        self.assertNotIn('main', wavelink.Pool.nodes)
        self.assertTrue(cog._node_session.closed)

    async def test_failed_connection_has_one_attempt_and_closes_resources(self):
        attempts = []
        status = 503
        async def fail(request):
            attempts.append(request.path)
            return web.Response(status=status)
        app = web.Application()
        app.router.add_get('/v4/websocket', fail)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        bot = SimpleNamespace(wait_until_ready=AsyncMock(), user=SimpleNamespace(id=42), dispatch=Mock())
        cog = Music(bot)
        try:
            for status in (503, 401):
                with self.subTest(status=status):
                    attempts.clear()
                    with patch('cogs.music.LAVALINK_URI', f'http://127.0.0.1:{port}'), patch('cogs.music.LAVALINK_PASSWORD', 'invalid'):
                        await cog.connect_node()
                        await asyncio.sleep(.05)
                    self.assertEqual(attempts, ['/v4/websocket'])
                    self.assertIsNone(cog._node)
                    self.assertIsNone(cog._node_session)
                    self.assertNotIn('main', wavelink.Pool.nodes)
        finally:
            await cog.cog_unload()
            await runner.cleanup()

    async def test_missing_configuration_does_not_attempt_connection(self):
        bot = SimpleNamespace(wait_until_ready=AsyncMock())
        cog = Music(bot)
        with patch('cogs.music.LAVALINK_URI', ''), patch('cogs.music.wavelink.Pool.connect', new=AsyncMock()) as connect:
            await cog.connect_node()
        connect.assert_not_awaited()
        self.assertIsNone(cog._node_session)
