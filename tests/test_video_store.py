import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import psycopg

from cogs.videoscraper import VideoScraper
from tests import test_postgres_restore as pg_fixture
from utils import db
from utils.video_store import StoreUnavailable, VideoStore


@unittest.skipUnless(pg_fixture.PG_BIN and os.geteuid() != 0, 'PostgreSQL server binaries and a non-root user are required')
class VideoStoreIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        pg_fixture.PostgreSQLIntegrationTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        pg_fixture.PostgreSQLIntegrationTests.tearDownClass.__func__(cls)

    async def asyncSetUp(self):
        self.previous_cwd = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        async def wait():
            await asyncio.Event().wait()
        self.cog = VideoScraper(SimpleNamespace(wait_until_ready=wait))
        await self.cog.cog_load()
        async with await psycopg.AsyncConnection.connect(self.url) as connection:
            for table in ('liability_video_sources_v1', 'liability_video_scrapers_v1', 'liability_video_migrations_v1', 'bot_kv'):
                await connection.execute(f'DROP TABLE IF EXISTS {table}')
            await connection.execute('CREATE TABLE bot_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            await connection.execute("INSERT INTO bot_kv VALUES ('scraper_cfg', 'original')")
        self.stores = []

    async def asyncTearDown(self):
        for store in self.stores:
            await store.close()
        await self.cog.cog_unload()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous_cwd)
        self.directory.cleanup()

    def store(self):
        with patch.dict(os.environ, {'DATABASE_URL': self.url}):
            store = VideoStore()
        self.stores.append(store)
        return store

    async def test_persists_changes_cursors_and_reset_across_fresh_deploy(self):
        await self.cog.set_field(1, 'target_id', 11)
        await db.execute('INSERT INTO video_scraper_sources (guild_id,channel_id,operator_id,label,cursor,item_index) '
                         'VALUES (?,?,?,?,?,?)', 1, 12, 0, 'imported', 100, 0)
        first = self.store()
        await first.initialize()
        self.cog.store = first
        await self.cog.set_field(1, 'prefix', 'changed')
        await first.execute('UPDATE video_scraper_sources SET operator_id=? WHERE guild_id=? AND channel_id=?', 5, 1, 12)
        await self.cog.cursor(1, 12, 101, 1)
        await first.close()
        # An old or newly restored SQLite database must not overwrite durable edits.
        await db.execute('UPDATE video_scrapers SET prefix=? WHERE guild_id=?', 'stale', 1)
        second = self.store()
        await second.initialize()
        self.cog.store = second
        self.assertEqual((await self.cog.config(1))[5], 'changed')
        self.assertEqual(await second.fetchone('SELECT operator_id,cursor,item_index FROM video_scraper_sources WHERE guild_id=? AND channel_id=?', 1, 12), (5, 101, 1))
        async with await psycopg.AsyncConnection.connect(self.url) as connection:
            self.assertEqual(await (await connection.execute("SELECT value FROM bot_kv WHERE key='scraper_cfg'")).fetchone(), ('original',))
        # Simulate a fresh deploy with an empty SQLite database.
        await db.execute('DELETE FROM video_scraper_sources WHERE guild_id=?', 1)
        await db.execute('DELETE FROM video_scrapers WHERE guild_id=?', 1)
        fresh = self.store()
        await fresh.initialize()
        self.assertEqual((await fresh.fetchone('SELECT prefix FROM video_scrapers WHERE guild_id=?', 1)), ('changed',))
        self.assertEqual(await fresh.fetchone('SELECT operator_id,cursor FROM video_scraper_sources WHERE guild_id=?', 1), (5, 101))
        # Stale legacy import data must not recreate anything after reset.
        await db.execute('INSERT INTO video_scrapers (guild_id,prefix) VALUES (?,?)', 1, 'stale')
        await db.execute('INSERT INTO video_scraper_sources (guild_id,channel_id,operator_id) VALUES (?,?,?)', 1, 12, 0)
        await second.reset(1)
        third = self.store()
        await third.initialize()
        self.assertIsNone(await third.fetchone('SELECT guild_id FROM video_scrapers WHERE guild_id=?', 1))
        self.assertIsNone(await third.fetchone('SELECT channel_id FROM video_scraper_sources WHERE guild_id=?', 1))

    async def test_scheduled_claim_is_atomic_between_instances(self):
        first, second = self.store(), self.store()
        await first.initialize()
        await second.initialize()
        await first.execute('INSERT INTO video_scrapers (guild_id,enabled,next_run) VALUES (?,1,?)', 7, 0)
        claims = await asyncio.gather(first.claim(7, 100, 200), second.claim(7, 100, 200))
        self.assertEqual(sorted(claims), [False, True])
        async with first.run_guard(7) as acquired:
            self.assertTrue(acquired)
            async with second.run_guard(7) as other:
                self.assertFalse(other)
        async with second.run_guard(7) as acquired:
            self.assertTrue(acquired)

    async def test_scraper_posts_and_saves_cursor_in_postgresql(self):
        store = self.store()
        await store.initialize()
        self.cog.store = store
        await self.cog.set_field(1, 'target_id', 11)
        await store.execute('INSERT INTO video_scraper_sources (guild_id,channel_id,operator_id) VALUES (?,?,?)', 1, 12, 5)
        actor, bot_member = SimpleNamespace(id=5), SimpleNamespace(id=6)
        permissions = lambda _: SimpleNamespace(view_channel=True, read_message_history=True, send_messages=True, attach_files=True)
        target = SimpleNamespace(id=11, send=AsyncMock(), permissions_for=permissions)
        guild = SimpleNamespace(id=1, me=bot_member, filesize_limit=8_000_000,
                                fetch_member=AsyncMock(return_value=actor), get_channel=lambda _: target)
        item = SimpleNamespace(id=101, content='', embeds=[], attachments=[SimpleNamespace(filename='clip.mp4', url='https://cdn.example/clip.mp4')])
        async def history(limit, after, oldest_first):
            yield item
        source = SimpleNamespace(id=12, guild=guild, permissions_for=permissions, history=history)
        self.cog.bot.get_guild = lambda _: guild
        self.cog.bot.get_channel = lambda _: source
        with patch('cogs.videoscraper.fetch_public', AsyncMock(return_value=b'synthetic')):
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))
        target.send.assert_awaited_once()
        await store.close()
        fresh = self.store()
        await fresh.initialize()
        self.assertEqual(await fresh.fetchone('SELECT cursor,item_index FROM video_scraper_sources WHERE guild_id=?', 1), (101, 0))

    async def test_unavailable_database_does_not_fall_back_or_disclose_credentials(self):
        store = self.store()
        with patch('utils.video_store.psycopg.AsyncConnection.connect', AsyncMock(side_effect=psycopg.OperationalError('secret'))):
            with self.assertLogs(level='WARNING') as logs:
                with self.assertRaises(StoreUnavailable) as error:
                    await store.execute('INSERT INTO video_scrapers (guild_id) VALUES (?)', 7)
        self.assertNotIn('secret', str(error.exception) + ' '.join(logs.output))
        self.assertIsNone(await db.fetchone('SELECT guild_id FROM video_scrapers WHERE guild_id=?', 7))
