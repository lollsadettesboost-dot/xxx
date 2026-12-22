import asyncio
import datetime
import json
import os
import sqlite3
import tempfile
import unittest
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from cogs.capture import Capture, capture_timeline, cdn_urls, emoji_references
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

    async def enable_raw(self):
        await self.cog.cog_unload()
        self.bot._enable_debug_events = True
        self.cog = Capture(self.bot)
        await self.cog.cog_load()

    def gateway(self, kind, **payload):
        return json.dumps({'op': 0, 't': kind, 'd': {'guild_id': '10', 'channel_id': '11', **payload}})

    def gateway_message(self, message_id, author_id, content, **extra):
        return self.gateway('MESSAGE_CREATE', id=str(message_id), author={'id': str(author_id), 'bot': author_id == 40},
                            content=content, timestamp='2026-12-21T17:00:00+00:00', embeds=[], components=[],
                            attachments=[], flags=0, **extra)

    async def test_only_owner_can_use_commands(self):
        self.assertTrue(await self.cog.cog_check(self.ctx))
        self.ctx.author = NS(id=21)
        with self.assertRaises(commands.NotOwner):
            await self.cog.cog_check(self.ctx)
        self.ctx.guild = None
        with self.assertRaises(commands.NoPrivateMessage):
            await self.cog.cog_check(self.ctx)

    async def test_owner_evidence_is_recorded_with_attachment_and_exported(self):
        sid = await self.begin()
        self.cog.queue_media = AsyncMock()
        attachment = {'url': 'https://cdn.discordapp.com/attachments/1/2/screenshot.png',
                      'filename': 'screenshot.png'}
        self.ctx.message = NS(id=301, attachments=[NS(to_dict=lambda: attachment)])
        await Capture.note.callback(self.cog, self.ctx, description='Private warning after pressing Next')
        self.cog.queue_media.assert_awaited_once()
        await Capture.stop.callback(self.cog, self.ctx)
        with zipfile.ZipFile(await self.cog.archive(sid)) as archive:
            event = json.loads(archive.read('events.json'))[0]
            timeline = json.loads(archive.read('timeline.json'))
        self.assertEqual(event['type'], 'evidence')
        self.assertEqual(event['data']['attachments'], [attachment])
        self.assertEqual(timeline[0]['association'], 'owner_provided')
        self.assertIn('Private warning', timeline[0]['description'])

    async def test_owner_evidence_requires_access_and_active_session(self):
        sid = await self.begin()
        self.ctx.message = NS(id=301, attachments=[])
        self.access = False
        await Capture.note.callback(self.cog, self.ctx, description='test')
        self.assertEqual((await db.fetchone('SELECT event_count FROM capture_sessions WHERE id=?', sid))[0], 0)

    async def test_evidence_screenshot_is_downloaded_into_export(self):
        sid = await self.begin()
        attachment = {'url': 'https://cdn.discordapp.com/attachments/1/2/screenshot.png', 'filename': 'screenshot.png'}
        self.ctx.message = NS(id=301, attachments=[NS(to_dict=lambda: attachment)])
        class Content:
            async def iter_chunked(self, size): yield b'screenshot'
        class Response:
            status, content_length, content = 200, 10, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs): return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await Capture.note.callback(self.cog, self.ctx, description='Private warning')
            await Capture.stop.callback(self.cog, self.ctx)
            await Capture.export.callback(self.cog, self.ctx, sid)
        with zipfile.ZipFile(self.owner.send.await_args.kwargs['file'].fp) as archive:
            media = json.loads(archive.read('media.json'))
            self.assertEqual(archive.read(media[0]['file']), b'screenshot')

    async def test_legacy_session_schema_migrates_without_losing_data(self):
        await db.execute('INSERT INTO capture_sessions (guild_id,channel_id,owner_id,target_id,started) VALUES (?,?,?,?,?)',
                         10, 11, 20, 40, 100)
        try:
            await db.execute('ALTER TABLE capture_sessions DROP COLUMN command_prefix')
        except sqlite3.OperationalError as exc:
            self.skipTest(f'SQLite cannot construct the legacy test schema: {exc}')
        first, second = Capture(self.bot), Capture(self.bot)
        await asyncio.gather(first.cog_load(), second.cog_load())
        self.assertEqual(await db.fetchone('SELECT owner_id,target_id,command_prefix FROM capture_sessions'), (20, 40, ','))
        await first.cog_unload()
        await second.cog_unload()

    async def test_gateway_records_raw_components_commands_and_owner_reactions_in_order(self):
        await self.enable_raw()
        await Capture.start.callback(self.cog, self.ctx, self.target, '!')
        sid = (await self.cog.session(self.ctx))[0]
        self.cog.queue_media = AsyncMock()
        await self.cog.on_socket_raw_receive(self.gateway_message(201, 20, '!help'))
        await self.cog.on_socket_raw_receive(self.gateway_message(202, 21, '!private'))
        await self.cog.on_socket_raw_receive(self.gateway_message(203, 20, '!capture status'))
        unknown = {'type': 24, 'items': [{'label': 'Shades', 'expanded': False,
                                       'components': [{'type': 10, 'content': 'Nested details'}]}]}
        packet = {'op': 0, 't': 'MESSAGE_CREATE', 'd': {
            'id': '204', 'guild_id': '10', 'channel_id': '11', 'author': {'id': '40', 'bot': True},
            'timestamp': '2026-12-21T17:00:01+00:00', 'content': '<:white:123456789012345678>',
            'embeds': [], 'attachments': [], 'flags': 32768,
            'components': [{'type': 17, 'components': [unknown]}],
            'message_reference': {'message_id': '201'},
            'referenced_message': {'content': 'unrelated message that must not be copied'},
            'poll': {'question': {'text': 'Original field'}},
        }}
        await self.cog.on_socket_raw_receive(json.dumps(packet))
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_UPDATE', id='204',
                                                           components=[{'type': 17, 'components': [unknown]}],
                                                           future_field={'preserved': True}))
        emoji = {'id': '123456789012345678', 'name': 'white', 'animated': False}
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_REACTION_ADD', message_id='204', user_id='21', emoji=emoji))
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_REACTION_ADD', message_id='204', user_id='20', emoji=emoji))
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_DELETE', id='204'))
        await Capture.stop.callback(self.cog, self.ctx)
        archive = await self.cog.archive(sid)
        with zipfile.ZipFile(archive) as zf:
            raw = zf.read('events.json').decode()
            events, timeline = json.loads(raw), json.loads(zf.read('timeline.json'))
            manifest = json.loads(zf.read('manifest.json'))
        self.assertEqual([e['type'] for e in events], ['command', 'create', 'update', 'reaction_add', 'delete'])
        self.assertEqual(events[0]['data']['content'], '!help')
        self.assertEqual(events[1]['data']['components'][0]['components'][0], unknown)
        self.assertEqual(events[1]['data']['poll']['question']['text'], 'Original field')
        self.assertTrue(events[2]['data']['future_field']['preserved'])
        self.assertIn('future_field', events[2]['data']['_capture']['updated_fields'])
        self.assertNotIn('unrelated message that must not be copied', raw)
        self.assertTrue(all(entry['association'] == 'reply' for entry in timeline))
        self.assertTrue(all(entry['command'] == '!help' for entry in timeline))
        self.assertEqual(manifest['gateway_creates'], 1)
        self.assertEqual(manifest['normalized_or_legacy_creates'], 0)

    async def test_gateway_inferred_commands_stay_with_original_message_after_new_command(self):
        await self.enable_raw()
        sid = await self.begin()
        self.cog.queue_media = AsyncMock()
        await self.cog.on_socket_raw_receive(self.gateway_message(201, 20, ',help'))
        await self.cog.on_socket_raw_receive(self.gateway_message(202, 40, 'First'))
        await self.cog.on_socket_raw_receive(self.gateway_message(203, 20, ',roles'))
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_UPDATE', id='202', content='First updated'))
        await self.cog.on_socket_raw_receive(self.gateway_message(204, 40, 'Second'))
        await Capture.stop.callback(self.cog, self.ctx)
        with zipfile.ZipFile(await self.cog.archive(sid)) as zf:
            timeline = json.loads(zf.read('timeline.json'))
        self.assertEqual([(item['type'], item['command']) for item in timeline],
                         [('create', ',help'), ('update', ',help'), ('create', ',roles')])
        self.assertTrue(all(item['association'] == 'recent_command_inferred' for item in timeline))

    def test_timeline_uses_receipt_time_and_never_calls_a_guess_exact(self):
        events = [
            {'sequence': 1, 'type': 'command', 'message_id': '101', 'timestamp': 100,
             'data': {'content': ',help', '_capture': {'received_at_ms': 100_000}}},
            {'sequence': 2, 'type': 'create', 'message_id': '102', 'timestamp': 100,
             'data': {'_capture': {'received_at_ms': 161_000}}},
            {'sequence': 3, 'type': 'create', 'message_id': '103', 'timestamp': 100,
             'data': {'reference_message_id': '101', '_capture': {'received_at_ms': 162_000}}},
            {'sequence': 4, 'type': 'create', 'message_id': '104', 'timestamp': 100,
             'data': {'_capture': {'source': 'rest_snapshot', 'received_at_ms': 101_000}}},
        ]
        result = capture_timeline(events)
        self.assertEqual(result[0]['association'], 'unattributed')
        self.assertEqual(result[1]['association'], 'reply')
        self.assertEqual(result[2]['association'], 'unattributed')

    async def test_normalized_mode_still_records_owner_commands_without_capture_management(self):
        sid = await self.begin()
        await self.cog.on_message(self.message(ident=201, author=self.owner, content=',help'))
        await self.cog.on_message(self.message(ident=202, author=self.owner, content=',capture status'))
        await self.cog.on_message(self.message(ident=203, author=NS(id=21, bot=False), content=',other'))
        events = await db.fetchall('SELECT kind,payload FROM capture_events WHERE session_id=? ORDER BY id', sid)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0][0], json.loads(events[0][1])['content']), ('command', ',help'))

    async def test_raw_capture_resumes_seen_messages_after_cog_restart(self):
        await self.enable_raw()
        sid = await self.begin()
        self.cog.queue_media = AsyncMock()
        await self.cog.on_socket_raw_receive(self.gateway_message(201, 40, 'initial'))
        await self.cog.raw_queue.join()
        await self.cog.cog_unload()
        self.cog = Capture(self.bot)
        await self.cog.cog_load()
        self.cog.queue_media = AsyncMock()
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_UPDATE', id='201', content='after reload'))
        await self.cog.raw_queue.join()
        rows = await db.fetchall('SELECT kind,payload FROM capture_events WHERE session_id=? ORDER BY id', sid)
        self.assertEqual([row[0] for row in rows], ['create', 'update'])
        self.assertEqual(json.loads(rows[1][1])['content'], 'after reload')
        issues = await db.fetchall('SELECT kind FROM capture_issues WHERE session_id=?', sid)
        self.assertIn('capture resumed after restart; events may be missing', [row[0] for row in issues])

    async def test_gateway_disconnect_is_reported_without_stopping_capture(self):
        await self.enable_raw()
        sid = await self.begin()
        await self.cog.on_disconnect()
        self.assertTrue((await self.cog.session(self.ctx, sid))[2])
        await Capture.stop.callback(self.cog, self.ctx)
        with zipfile.ZipFile(await self.cog.archive(sid)) as zf:
            issues = json.loads(zf.read('manifest.json'))['issues']
        self.assertEqual(issues[0]['kind'], 'gateway disconnected; events may be missing')

    async def test_snapshot_saves_current_raw_state_and_tracks_future_updates(self):
        await self.enable_raw()
        sid = await self.begin()
        self.cog.queue_media = AsyncMock()
        mid = 123456789012345678
        unknown = {'type': 24, 'items': [{'label': 'Shades'}]}
        self.bot.http = NS(get_message=AsyncMock(return_value={
            'id': str(mid), 'channel_id': '11', 'author': {'id': '40'},
            'components': [{'type': 17, 'components': [unknown]}], 'content': 'current',
            'referenced_message': {'content': 'private to another participant'},
        }))
        await Capture.capture_snapshot.callback(self.cog, self.ctx, str(mid))
        await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_UPDATE', id=str(mid), content='updated'))
        await Capture.stop.callback(self.cog, self.ctx)
        with zipfile.ZipFile(await self.cog.archive(sid)) as archive:
            events = json.loads(archive.read('events.json'))
            manifest = json.loads(archive.read('manifest.json'))
        self.assertEqual([event['type'] for event in events], ['create', 'update'])
        self.assertEqual(events[0]['data']['components'][0]['components'][0], unknown)
        self.assertEqual(events[0]['data']['_capture']['source'], 'rest_snapshot')
        self.assertNotIn('referenced_message', events[0]['data'])
        self.assertEqual(events[1]['data']['content'], 'updated')
        self.assertEqual((manifest['rest_snapshot_creates'], manifest['normalized_or_legacy_creates']), (1, 0))

    async def test_snapshot_does_not_overwrite_gateway_update_during_fetch(self):
        await self.enable_raw()
        sid = await self.begin()
        self.cog.queue_media = AsyncMock()
        mid = 123456789012345678
        await self.cog.on_socket_raw_receive(self.gateway_message(mid, 40, 'old'))
        await self.cog.raw_queue.join()

        async def fetch(*_):
            await self.cog.on_socket_raw_receive(self.gateway('MESSAGE_UPDATE', id=str(mid), content='new'))
            await self.cog.raw_queue.join()
            return {'id': str(mid), 'channel_id': '11', 'author': {'id': '40'}, 'content': 'old'}

        self.bot.http = NS(get_message=AsyncMock(side_effect=fetch))
        await Capture.capture_snapshot.callback(self.cog, self.ctx, str(mid))
        self.assertIn('newer state was kept', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        events = await db.fetchall('SELECT kind,payload FROM capture_events WHERE session_id=? ORDER BY id', sid)
        self.assertEqual([row[0] for row in events], ['create', 'update'])
        self.assertEqual(json.loads(events[-1][1])['content'], 'new')

    async def test_snapshot_rejects_other_author_and_invalid_id(self):
        await self.enable_raw()
        sid = await self.begin()
        mid = '123456789012345678'
        self.bot.http = NS(get_message=AsyncMock(return_value={
            'id': mid, 'channel_id': '11', 'author': {'id': '21'}, 'content': 'other user',
        }))
        await Capture.capture_snapshot.callback(self.cog, self.ctx, mid)
        await Capture.capture_snapshot.callback(self.cog, self.ctx, '9999999999999999999999999')
        self.assertEqual((await db.fetchone('SELECT event_count FROM capture_sessions WHERE id=?', sid))[0], 0)
        self.bot.http.get_message.assert_awaited_once()

    async def test_target_prefix_and_limits_are_shown_without_pinging(self):
        await Capture.start.callback(self.cog, self.ctx, self.target, '!')
        await Capture.status.callback(self.cog, self.ctx)
        output = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Command prefix', output)
        self.assertIn('JSON', output)
        self.assertIn('Failed media attempts', output)

    async def test_gateway_overflow_stops_and_keeps_issue_after_resume(self):
        await self.enable_raw()
        sid = await self.begin()
        with patch.object(self.cog.raw_queue, 'put_nowait', side_effect=asyncio.QueueFull):
            await self.cog.on_socket_raw_receive(self.gateway_message(201, 40, 'response'))
        await asyncio.gather(*list(self.cog.overflow_tasks))
        self.assertEqual((await self.cog.session(self.ctx, sid))[5], 'gateway backlog overflow')
        await Capture.resume.callback(self.cog, self.ctx, sid)
        await Capture.stop.callback(self.cog, self.ctx)
        with zipfile.ZipFile(await self.cog.archive(sid)) as zf:
            manifest = json.loads(zf.read('manifest.json'))
        self.assertEqual(manifest['issues'][0]['kind'], 'gateway backlog overflow')

    async def test_gateway_ignores_unscoped_events_and_stops_on_access_loss(self):
        await self.enable_raw()
        sid = await self.begin()
        await self.cog.on_socket_raw_receive('[]')
        await self.cog.on_socket_raw_receive(b'\xff')
        await self.cog.on_socket_raw_receive(json.dumps({'t': 'READY', 'd': {'token': 'never saved'}}))
        await self.cog.on_socket_raw_receive(json.dumps({'t': 'MESSAGE_CREATE', 'd': {
            'guild_id': '10', 'channel_id': '99', 'id': '201', 'author': {'id': '40'}, 'content': 'other channel'}}))
        self.access = False
        await self.cog.on_socket_raw_receive(self.gateway_message(202, 40, 'target response'))
        await self.cog.raw_queue.join()
        saved = await self.cog.session(self.ctx, sid)
        self.assertEqual((saved[2], saved[3], saved[5]), (0, 0, 'channel access lost'))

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
        issues = await db.fetchall('SELECT kind FROM capture_issues WHERE session_id=?', sid)
        self.assertEqual(issues, [('capture limit reached; last event was not recorded',)])
        await Capture.resume.callback(self.cog, self.ctx, sid)
        self.assertFalse((await self.cog.session(self.ctx, sid))[2])

    async def test_developer_commands_are_not_saved_in_either_mode(self):
        sid = await self.begin()
        for content in (',dev sh secret', ',DeV py secret', ',devjsk token'):
            await self.cog.on_message(self.message(author=self.owner, content=content))
        self.assertEqual(await db.fetchall('SELECT kind FROM capture_events WHERE session_id=?', sid), [])
        await self.enable_raw()
        for n, content in enumerate((',dev sh secret', ',DeV py secret', ',devjsk token'), 1):
            await self.cog.on_socket_raw_receive(self.gateway_message(n, self.owner.id, content))
        await self.cog.raw_queue.join()
        self.assertEqual(await db.fetchall('SELECT kind FROM capture_events WHERE session_id=?', sid), [])

    async def test_command_arguments_are_private_by_default_and_opt_in(self):
        sid = await self.begin()
        self.cog.record_arguments = False
        await self.cog.on_message(self.message(ident=201, author=self.owner, content=',help sensitive'))
        payload = json.loads((await db.fetchone('SELECT payload FROM capture_events WHERE session_id=?', sid))[0])
        self.assertEqual(payload['content'], ',help')
        self.cog.record_arguments = True
        await self.cog.on_message(self.message(ident=202, author=self.owner, content=',help details'))
        rows = await db.fetchall('SELECT payload FROM capture_events WHERE session_id=? ORDER BY id', sid)
        self.assertEqual(json.loads(rows[1][0])['content'], ',help details')
        await self.enable_raw()
        self.cog.record_arguments = False
        await self.cog.on_socket_raw_receive(self.gateway_message(203, self.owner.id, ',help secret'))
        await self.cog.raw_queue.join()
        rows = await db.fetchall('SELECT payload FROM capture_events WHERE session_id=? ORDER BY id', sid)
        self.assertEqual(json.loads(rows[2][0])['content'], ',help')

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

    def test_assets_include_all_custom_emoji_stickers_and_nested_media(self):
        emoji_ids = [str(123456789012345670 + index) for index in range(15)]
        data = {'content': ' '.join(f'<:icon_{i}:{value}>' for i, value in enumerate(emoji_ids)),
                'author': {'id': '223456789012345678', 'avatar': 'avatarhash'},
                'embeds': [{'author': {'icon_url': 'https://cdn.discordapp.com/icons/1/icon.png'}}],
                'components': [{'type': 24, 'items': [{'emoji': {'id': '323456789012345678', 'name': 'spin', 'animated': True},
                                                       'components': [{'media': {'url': 'https://media.discordapp.net/example.png'}}]}]}],
                'sticker_items': [{'id': '423456789012345678', 'format_type': 2}]}
        urls = cdn_urls(data)
        self.assertTrue(all(f'https://cdn.discordapp.com/emojis/{value}.png' in urls for value in emoji_ids))
        self.assertIn('https://cdn.discordapp.com/emojis/323456789012345678.gif', urls)
        self.assertIn('https://cdn.discordapp.com/stickers/423456789012345678.png', urls)
        self.assertIn('https://cdn.discordapp.com/avatars/223456789012345678/avatarhash.png', urls)
        self.assertIn('https://cdn.discordapp.com/icons/1/icon.png', urls)
        refs = emoji_references(data)
        self.assertEqual(refs[emoji_ids[0]]['names'], {'icon_0'})
        self.assertTrue(refs['323456789012345678']['animated'])

    async def test_emoji_index_and_missing_media_report_failed_downloads(self):
        sid = await self.begin()
        emoji_id = '123456789012345678'
        url = f'https://cdn.discordapp.com/emojis/{emoji_id}.png'
        data = {'id': '101', 'content': f'<:custom_name:{emoji_id}>', 'components': []}
        await self.cog.append(sid, 'create', 101, data)
        class Response:
            status, content_length = 403, 0
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs): return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await self.cog.fetch_media(sid, url)
        archive = await self.cog.archive(sid)
        with zipfile.ZipFile(archive) as zf:
            index = json.loads(zf.read('emojis.json'))
            missing = json.loads(zf.read('missing-media.json'))
            manifest = json.loads(zf.read('manifest.json'))
        self.assertEqual(index[0]['names'], ['custom_name'])
        self.assertIsNone(index[0]['file'])
        self.assertEqual(index[0]['reason'], 'HTTP 403')
        self.assertEqual(missing, [{'source_url': url, 'reason': 'HTTP 403'}])
        self.assertEqual(manifest['missing_assets'], 1)

    async def test_successful_retry_removes_asset_failure(self):
        sid = await self.begin()
        url = 'https://cdn.discordapp.com/emojis/123456789012345678.png'
        await self.cog.media_failed(sid, url, 'network error or timeout')
        class Content:
            async def iter_chunked(self, size): yield b'emoji'
        class Response:
            status, content_length, content = 200, 5, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs): return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await self.cog.fetch_media(sid, url)
        self.assertIsNone(await db.fetchone('SELECT reason FROM capture_media_failures WHERE session_id=? AND url=?', sid, url))
        self.assertEqual((await db.fetchone('SELECT content FROM capture_media WHERE session_id=? AND url=?', sid, url))[0], b'emoji')

    async def test_saved_static_and_animated_emoji_are_indexed_by_name(self):
        sid = await self.begin()
        data = {'id': '101', 'content': '<:white:123456789012345678> <a:spin:223456789012345678>',
                'components': [{'emoji': {'id': '123456789012345678', 'name': 'white', 'animated': False}}]}
        await self.cog.append(sid, 'create', 101, data)
        class Content:
            async def iter_chunked(self, size): yield b'image bytes'
        class Response:
            status, content_length, content = 200, 11, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs): return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await self.cog.queue_media(sid, data)
            await asyncio.gather(*list(self.cog.pending.values()))
        with zipfile.ZipFile(await self.cog.archive(sid)) as zf:
            entries = {item['id']: item for item in json.loads(zf.read('emojis.json'))}
            self.assertEqual(entries['123456789012345678']['names'], ['white'])
            self.assertTrue(entries['223456789012345678']['animated'])
            self.assertTrue(entries['223456789012345678']['file'].endswith('.gif'))
            for item in entries.values():
                self.assertEqual(zf.read(item['file']), b'image bytes')

    async def test_pending_media_is_retried_on_private_export_after_restart(self):
        sid = await self.begin()
        url = 'https://cdn.discordapp.com/emojis/123456789012345678.png'
        started = asyncio.Event()
        async def unfinished(ident, source):
            started.set()
            await asyncio.Event().wait()
        self.cog.fetch_media = unfinished
        await self.cog.queue_media(sid, {'content': '<:icon:123456789012345678>'})
        await started.wait()
        self.assertEqual((await db.fetchone('SELECT reason FROM capture_media_failures WHERE session_id=? AND url=?', sid, url))[0], 'pending')
        await self.cog.cog_unload()
        self.cog = Capture(self.bot)
        await self.cog.cog_load()
        await Capture.stop.callback(self.cog, self.ctx)
        class Content:
            async def iter_chunked(self, size): yield b'emoji'
        class Response:
            status, content_length, content = 200, 5, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs): return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await Capture.export.callback(self.cog, self.ctx, sid)
        self.owner.send.assert_awaited_once()
        with zipfile.ZipFile(self.owner.send.await_args.kwargs['file'].fp) as zf:
            self.assertEqual(len(json.loads(zf.read('media.json'))), 1)
            self.assertEqual(json.loads(zf.read('missing-media.json')), [])

    async def test_export_backfills_emoji_from_legacy_events(self):
        sid = await self.begin()
        await self.cog.append(sid, 'mark', None, {'label': 'old session'})
        await self.cog.append(sid, 'create', 101, {'content': '<:legacy:123456789012345678>', 'components': []})
        await Capture.stop.callback(self.cog, self.ctx)
        class Content:
            async def iter_chunked(self, size): yield b'legacy emoji'
        class Response:
            status, content_length, content = 200, 12, Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        class Client:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def get(self, requested, **kwargs): return Response()
        with patch('cogs.capture.aiohttp.ClientSession', Client):
            await Capture.export.callback(self.cog, self.ctx, sid)
        with zipfile.ZipFile(self.owner.send.await_args.kwargs['file'].fp) as zf:
            index = json.loads(zf.read('emojis.json'))
            timeline = json.loads(zf.read('timeline.json'))
            manifest = json.loads(zf.read('manifest.json'))
            self.assertEqual(zf.read(index[0]['file']), b'legacy emoji')
            self.assertEqual(timeline[0]['association'], 'marker_inferred')
            self.assertEqual(manifest['normalized_or_legacy_creates'], 1)

    async def test_duplicate_media_events_start_one_download(self):
        sid = await self.begin()
        started, finish = asyncio.Event(), asyncio.Event()
        calls = []
        async def deferred(ident, url):
            calls.append(url)
            started.set()
            await finish.wait()
        self.cog.fetch_media = deferred
        data = {'content': '<:icon:123456789012345678>'}
        await asyncio.gather(self.cog.queue_media(sid, data), self.cog.queue_media(sid, data))
        await started.wait()
        self.assertEqual(len(calls), 1)
        finish.set()
        await asyncio.gather(*list(self.cog.pending.values()))
