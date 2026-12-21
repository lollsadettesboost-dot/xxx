import asyncio
import datetime
import json
import os
import tempfile
import unittest
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from cogs.capture import Capture, cdn_urls
from utils import db


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.owner = NS(id=20, send=AsyncMock())
        self.me = NS(id=30)
        self.access = True
        self.channel = NS(id=11, permissions_for=lambda _: NS(view_channel=self.access, read_message_history=self.access))
        self.guild = NS(id=10, me=self.me, get_member=lambda uid: self.owner if uid == self.owner.id else None,
                        get_channel_or_thread=lambda cid: self.channel if cid == self.channel.id else None)
        self.bot = NS(user=self.me, is_owner=AsyncMock(side_effect=lambda user: user.id == self.owner.id),
                      get_guild=lambda gid: self.guild if gid == self.guild.id else None)
        self.cog = Capture(self.bot)
        await self.cog.cog_load()
        self.ctx = NS(guild=self.guild, channel=self.channel, author=self.owner, clean_prefix=',', send=AsyncMock())
        self.target = NS(id=40, bot=True)

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    def message(self, *, ident=101, author=None, channel=None, content='hello'):
        return NS(id=ident, guild=self.guild, channel=channel or self.channel, author=author or self.target,
                  created_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc), edited_at=None,
                  content=content, embeds=[NS(to_dict=lambda: {'description': 'the embed'})],
                  components=[NS(to_dict=lambda: {'type': 1, 'components': [
                      {'type': 2, 'label': 'Next', 'custom_id': 'next'}]})],
                  attachments=[], flags=NS(value=0), reference=None)

    async def begin(self):
        await Capture.start.callback(self.cog, self.ctx, self.target)
        return (await self.cog.session(self.ctx))[0]

    async def test_only_owner_can_use_commands(self):
        self.assertTrue(await self.cog.cog_check(self.ctx))
        self.ctx.author = NS(id=21)
        with self.assertRaises(commands.NotOwner):
            await self.cog.cog_check(self.ctx)
        self.ctx.guild = None
        with self.assertRaises(commands.NoPrivateMessage):
            await self.cog.cog_check(self.ctx)

    async def test_create_update_delete_and_mark_survive_restart_and_export(self):
        sid = await self.begin()
        await Capture.mark.callback(self.cog, self.ctx, label=',help')
        await self.cog.on_message(self.message())
        payload = NS(guild_id=10, channel_id=11, message_id=101,
                     data={'content': 'changed', 'components': [{'type': 1, 'components': []}]})
        await self.cog.on_raw_message_edit(payload)
        await self.cog.on_raw_message_delete(payload)
        await self.cog.on_message(self.message(ident=102, author=NS(id=41, bot=True)))
        await Capture.stop.callback(self.cog, self.ctx)
        await self.cog.on_message(self.message(ident=103))
        replacement = Capture(self.bot)
        await replacement.cog_load()
        self.cog = replacement
        saved = await self.cog.session(self.ctx, sid)
        self.assertFalse(saved[2])
        self.assertEqual(saved[3], 4)
        archive = await self.cog.archive(sid)
        with zipfile.ZipFile(archive) as zf:
            events = json.loads(zf.read('events.json'))
            manifest = json.loads(zf.read('manifest.json'))
        self.assertEqual([e['type'] for e in events], ['mark', 'create', 'update', 'delete'])
        self.assertEqual(events[0]['data']['label'], ',help')
        self.assertEqual(events[1]['data']['components'][0]['components'][0]['label'], 'Next')
        self.assertEqual(events[2]['data']['embeds'][0]['description'], 'the embed')
        self.assertEqual(events[2]['data']['content'], 'changed')
        self.assertEqual(manifest['target_id'], 40)
        await Capture.resume.callback(self.cog, self.ctx, sid)
        await self.cog.on_message(self.message(ident=104))
        self.assertEqual((await self.cog.session(self.ctx, sid))[3], 5)

    async def test_invalid_target_channel_scope_and_access_loss(self):
        await Capture.start.callback(self.cog, self.ctx, NS(id=5, bot=False))
        self.assertIsNone(await self.cog.session(self.ctx))
        sid = await self.begin()
        wrong = self.message(channel=NS(id=99))
        await self.cog.on_message(wrong)
        self.access = False
        await self.cog.on_message(self.message())
        saved = await self.cog.session(self.ctx, sid)
        self.assertEqual((saved[2], saved[3], saved[5]), (0, 0, 'channel access lost'))

    async def test_only_seen_messages_get_update_or_delete(self):
        sid = await self.begin()
        raw = NS(guild_id=10, channel_id=11, message_id=987, data={'content': 'private?'})
        await self.cog.on_raw_message_edit(raw)
        await self.cog.on_raw_message_delete(raw)
        self.assertEqual((await self.cog.session(self.ctx, sid))[3], 0)

    async def test_bulk_delete_only_records_messages_that_were_captured(self):
        sid = await self.begin()
        await self.cog.on_message(self.message())
        await self.cog.on_raw_bulk_message_delete(NS(guild_id=10, channel_id=11, message_ids={101, 999}))
        events = await db.fetchall('SELECT kind,message_id FROM capture_events WHERE session_id=? ORDER BY id', sid)
        self.assertEqual(events, [('create', 101), ('delete', 101)])

    async def test_real_discord_components_survive_serialization(self):
        from discord.components import _component_factory
        sid = await self.begin()
        component = _component_factory({'type': 17, 'components': [
            {'type': 10, 'content': 'A panel'},
            {'type': 1, 'components': [
                {'type': 2, 'style': 2, 'label': 'Next', 'custom_id': 'next', 'disabled': False}
            ]}
        ]})
        message = self.message()
        message.components = [component]
        await self.cog.on_message(message)
        payload = json.loads((await db.fetchone('SELECT payload FROM capture_events WHERE session_id=?', sid))[0])
        self.assertEqual(payload['components'][0]['components'][1]['components'][0]['custom_id'], 'next')

    async def test_event_limit_is_transactional_and_stops_recording(self):
        sid = await self.begin()
        with patch('cogs.capture.EVENT_LIMIT', 1):
            results = await asyncio.gather(self.cog.append(sid, 'mark', None, {'label': 'one'}),
                                           self.cog.append(sid, 'mark', None, {'label': 'two'}))
        self.assertEqual(results.count(True), 1)
        saved = await self.cog.session(self.ctx, sid)
        self.assertEqual((saved[2], saved[3], saved[5]), (0, 1, 'limit reached'))

    async def test_export_to_owner_private_and_respects_channel(self):
        sid = await self.begin()
        await self.cog.on_message(self.message())
        await Capture.export.callback(self.cog, self.ctx, sid)
        self.owner.send.assert_not_awaited()
        await Capture.stop.callback(self.cog, self.ctx)
        await Capture.export.callback(self.cog, self.ctx, sid)
        self.owner.send.assert_awaited_once()
        attachment = self.owner.send.await_args.kwargs['file']
        self.assertEqual(attachment.filename, f'capture-{sid}.zip')
        self.owner.send.reset_mock()
        self.access = False
        await Capture.export.callback(self.cog, self.ctx, sid)
        self.owner.send.assert_not_awaited()

    async def test_delete_confirmation_respects_owner_and_retains_active_sessions(self):
        sid = await self.begin()
        await Capture.stop.callback(self.cog, self.ctx)
        await Capture.delete.callback(self.cog, self.ctx, sid)
        view = self.ctx.send.await_args.kwargs['view']
        button = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.label == 'Delete')
        response = NS(send_message=AsyncMock(), defer=AsyncMock())
        followup = NS(send=AsyncMock())
        interaction = NS(user=NS(id=21), guild_id=10, channel_id=11, channel=self.channel,
                         response=response, followup=followup)
        await button.callback(interaction)
        self.assertIsNotNone(await self.cog.session(self.ctx, sid))
        interaction.user = self.owner
        await Capture.resume.callback(self.cog, self.ctx, sid)
        await button.callback(interaction)
        self.assertIsNotNone(await self.cog.session(self.ctx, sid))
        self.assertIn('resumed', followup.send.await_args.args[0])
        await Capture.stop.callback(self.cog, self.ctx)
        await button.callback(interaction)
        self.assertIsNone(await self.cog.session(self.ctx, sid))

    async def test_media_store_limit_and_archive(self):
        sid = await self.begin()
        url = 'https://cdn.discordapp.com/attachments/1/example.png'
        class Content:
            async def iter_chunked(self, size):
                yield b'image bytes'
        class Response:
            status, content_length, content = 200, 11, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs):
                self.requested, self.options = requested, kwargs
                return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await self.cog.fetch_media(sid, url)
            await self.cog.fetch_media(sid, url)
            with patch('cogs.capture.MEDIA_LIMIT', 12):
                await self.cog.fetch_media(sid, 'https://cdn.discordapp.com/attachments/1/another.png')
        saved = await db.fetchone('SELECT media_bytes,dropped_media FROM capture_sessions WHERE id=?', sid)
        self.assertEqual(saved, (11, 1))
        archive = await self.cog.archive(sid)
        with zipfile.ZipFile(archive) as zf:
            manifest = json.loads(zf.read('media.json'))
            self.assertEqual(len(manifest), 1)
            self.assertEqual(zf.read(manifest[0]['file']), b'image bytes')

    async def test_download_rejects_unknown_host_and_oversize_stream(self):
        sid = await self.begin()
        with patch('cogs.capture.aiohttp.ClientSession') as http:
            await self.cog.fetch_media(sid, 'https://evil.example/private')
            http.assert_not_called()

        class Content:
            async def iter_chunked(self, size):
                yield b'1234'
                yield b'5678'
        class Response:
            status, content_length, content = 200, None, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs):
                assert kwargs['allow_redirects'] is False
                return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client), patch('cogs.capture.FILE_LIMIT', 5):
            await self.cog.fetch_media(sid, 'https://cdn.discordapp.com/a.png')
        saved = await db.fetchone('SELECT media_bytes,dropped_media FROM capture_sessions WHERE id=?', sid)
        self.assertEqual(saved, (0, 1))

    def test_cdn_allowlist_rejects_redirects_credentials_and_other_hosts(self):
        data = {'attachments': [
            {'url': 'https://cdn.discordapp.com/a.png'},
            {'url': 'http://cdn.discordapp.com/a.png'},
            {'url': 'https://cdn.discordapp.com.evil/a.png'},
            {'url': 'https://cdn.discordapp.com@evil/a.png'},
            {'url': 'https://cdn.discordapp.com:1234/a.png'},
            {'url': 'https://cdn.discordapp.com/a.png'}],
            'components': [{'media': {'url': 'https://media.discordapp.net/b.png'}}]}
        self.assertEqual(cdn_urls(data), ['https://cdn.discordapp.com/a.png',
                                          'https://media.discordapp.net/b.png'])
