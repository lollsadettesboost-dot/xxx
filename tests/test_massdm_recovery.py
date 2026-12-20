import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.messaging import Messaging
from utils import db


class MassDMRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.ready = asyncio.Event()
        self.users = {1: SimpleNamespace(id=1, send=AsyncMock()), 2: SimpleNamespace(id=2, send=AsyncMock())}
        self.channel = SimpleNamespace(send=AsyncMock())
        self.bot = SimpleNamespace(wait_until_ready=self.ready.wait, get_user=self.users.get,
                                   fetch_user=AsyncMock(), get_channel=lambda _: self.channel)
        self.cog = Messaging(self.bot)
        self.delay = patch('cogs.messaging.MASSDM_DELAY', 0)
        self.delay.start()
        await self.cog.cog_load()
        self.guild = SimpleNamespace(id=10, name='Server')

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        self.delay.stop()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def statuses(self):
        async with self.cog.massdm_conn.execute('SELECT user_id,status FROM massdm_targets ORDER BY user_id') as cursor:
            return dict(await cursor.fetchall())

    async def test_confirmed_job_is_persisted_and_sent_once(self):
        created = await self.cog.create_massdm(self.guild, 20, 'Hello', list(self.users.values()))
        self.assertTrue(created)
        await self.cog.massdm_workers[10]
        self.assertEqual(await self.statuses(), {1: 'sent', 2: 'sent'})
        for user in self.users.values():
            user.send.assert_awaited_once()
            self.assertFalse(user.send.await_args.kwargs['allowed_mentions'].everyone)
        async with self.cog.massdm_conn.execute('SELECT status,message FROM massdm_jobs WHERE guild_id=10') as cursor:
            self.assertEqual(await cursor.fetchone(), ('completed', ''))

    async def test_resuming_skips_inflight_delivery_with_unknown_outcome(self):
        await self.cog.massdm_conn.execute('INSERT INTO massdm_jobs VALUES (?,?,?,?,?)', (10, 20, 'Server', 'Hello', 'active'))
        await self.cog.massdm_conn.executemany('INSERT INTO massdm_targets VALUES (?,?,?,?)', [(10, 1, 0, 'sending'), (10, 2, 1, 'queued')])
        await self.cog.massdm_conn.commit()
        self.cog.start_massdm_worker(10)
        await self.cog.massdm_workers[10]
        self.assertEqual(await self.statuses(), {1: 'unknown', 2: 'sent'})
        self.users[1].send.assert_not_awaited()
        self.users[2].send.assert_awaited_once()
        self.assertIn('unconfirmed', str(self.channel.send.await_args.kwargs['view'].to_components()))

    async def test_stop_prevents_next_delivery(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def first_send(*args, **kwargs):
            started.set()
            await release.wait()
        self.users[1].send = AsyncMock(side_effect=first_send)
        await self.cog.create_massdm(self.guild, 20, 'Hello', list(self.users.values()))
        await asyncio.wait_for(started.wait(), 2)
        ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        await Messaging.massdm_stop.callback(self.cog, ctx)
        self.assertFalse(await self.cog.create_massdm(self.guild, 20, 'New message', [self.users[1]]))
        release.set()
        await self.cog.massdm_workers[10]
        self.users[1].send.assert_awaited_once()
        self.users[2].send.assert_not_awaited()
        self.assertEqual(await self.statuses(), {1: 'sent', 2: 'queued'})
        self.assertTrue(await self.cog.create_massdm(self.guild, 20, 'New message', [self.users[1]]))
        await self.cog.massdm_workers[10]
        self.assertEqual(await self.statuses(), {1: 'sent'})
