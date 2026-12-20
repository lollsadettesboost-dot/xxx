import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.videoscraper import VideoScraper, VideoScraperPanel, video_urls
from utils import db


def message(ident, urls=()):
    return SimpleNamespace(id=ident, content='', embeds=[],
                           attachments=[SimpleNamespace(filename=f'video{i}.mp4', url=url) for i, url in enumerate(urls)])


class VideoUrlTests(unittest.TestCase):
    def test_deduplicates_video_urls_and_ignores_invalid_urls(self):
        m = message(1, ['https://cdn.example/video.mp4'])
        m.content = 'https://cdn.example/video.mp4 https://[bad/video.mp4 https://example.com/photo.png'
        self.assertEqual(video_urls(m), ['https://cdn.example/video.mp4'])


class VideoScraperTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.actor = SimpleNamespace(id=5)
        self.me = SimpleNamespace(id=6)
        self.allowed = True
        perms = lambda member: SimpleNamespace(view_channel=self.allowed, read_message_history=self.allowed,
                                               send_messages=True, attach_files=True)
        self.target = SimpleNamespace(id=11, send=AsyncMock(), permissions_for=perms)
        self.guild = SimpleNamespace(id=1, me=self.me, filesize_limit=8_000_000,
                                     fetch_member=AsyncMock(return_value=self.actor), get_channel=lambda cid: self.target if cid == 11 else None)
        self.items = [message(10, ['https://cdn.example/one.mp4', 'https://cdn.example/two.mp4'])]
        async def history(limit, after, oldest_first):
            cursor = after.id if after else 0
            for item in [m for m in self.items if m.id > cursor][:limit]:
                yield item
        async def fetch_message(ident):
            return next(m for m in self.items if m.id == ident)
        self.source = SimpleNamespace(id=12, guild=self.guild, permissions_for=perms, history=history, fetch_message=fetch_message)
        async def wait():
            await asyncio.Event().wait()
        bot = SimpleNamespace(get_guild=lambda _: self.guild, get_channel=lambda _: self.source, wait_until_ready=wait)
        self.cog = VideoScraper(bot)
        await self.cog.cog_load()
        await self.cog.set_field(1, 'target_id', 11)
        await db.execute('INSERT INTO video_scraper_sources (guild_id,channel_id,operator_id) VALUES (?,?,?)', 1, 12, 5)

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await asyncio.sleep(0)
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_each_attachment_is_processed_once_before_history_cycles(self):
        with patch('cogs.videoscraper.fetch_public', AsyncMock(return_value=b'synthetic')) as fetch:
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))
            self.assertEqual(await self.cog.run_scraper(1, force=True), (0, 0))
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))
        self.assertEqual([call.args[0] for call in fetch.await_args_list],
                         ['https://cdn.example/one.mp4', 'https://cdn.example/two.mp4', 'https://cdn.example/one.mp4'])
        self.assertEqual(self.target.send.await_count, 3)
        self.assertFalse(self.target.send.await_args.kwargs['allowed_mentions'].everyone)
        self.assertIn('attachment://liability.mp4', str(self.target.send.await_args.kwargs['view'].to_components()))

    async def test_video_layout_matches_source_with_clean_footer(self):
        for field, value in [('title', '[SENSUAL](https://example.com) just posted'),
                             ('footer', '-# -# v3.8 | Made by pinkcorset')]:
            await self.cog.set_field(1, field, value)
        with patch('cogs.videoscraper.fetch_public', AsyncMock(return_value=b'synthetic')):
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))
        container = self.target.send.await_args.kwargs['view'].to_components()[0]
        parts = container['components']
        self.assertEqual([part['type'] for part in parts], [10, 14, 12, 14, 10])
        self.assertEqual(parts[0]['content'], '[SENSUAL](https://example.com) just posted')
        self.assertTrue(parts[1]['divider'])
        self.assertEqual(parts[1]['spacing'], 1)
        self.assertEqual(parts[2]['items'][0]['media']['url'], 'attachment://liability.mp4')
        self.assertFalse(parts[3]['divider'])
        self.assertEqual(parts[3]['spacing'], 1)
        self.assertEqual(parts[4]['content'], '-# v3.8 | Made by pinkcorset')

    async def test_access_revocation_prevents_reposting(self):
        self.allowed = False
        with patch('cogs.videoscraper.fetch_public', AsyncMock()) as fetch:
            self.assertEqual(await self.cog.run_scraper(1, force=True), (0, 1))
        fetch.assert_not_awaited()
        self.target.send.assert_not_awaited()

    async def test_access_revocation_during_download_prevents_reposting(self):
        async def fetch(*args, **kwargs):
            self.allowed = False
            return b'synthetic'
        with patch('cogs.videoscraper.fetch_public', fetch):
            self.assertEqual(await self.cog.run_scraper(1, force=True), (0, 0))
        self.target.send.assert_not_awaited()

    async def test_failed_send_keeps_cursor_for_retry(self):
        failure = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        self.target.send.side_effect = [failure, None]
        with patch('cogs.videoscraper.fetch_public', AsyncMock(return_value=b'synthetic')):
            self.assertEqual(await self.cog.run_scraper(1, force=True), (0, 1))
            self.assertEqual((await db.fetchone('SELECT cursor FROM video_scraper_sources WHERE guild_id=?', 1))[0], None)
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))

    async def test_source_cannot_become_its_own_destination(self):
        ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        self.source.mention = '<#12>'
        await VideoScraper.target.callback(self.cog, ctx, self.source)
        self.assertEqual((await self.cog.config(1))[1], 11)
        self.assertIn('different channels', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_imported_source_requires_access_verification(self):
        await db.execute('UPDATE video_scraper_sources SET operator_id=0,label=? WHERE guild_id=?', 'Old source', 1)
        self.guild.name, self.guild.icon = 'Server', None
        self.actor.guild_permissions = discord.Permissions(administrator=True)
        ctx = SimpleNamespace(guild=self.guild, author=self.actor, send=AsyncMock())
        view = await VideoScraperPanel(ctx, self.cog).view()
        self.assertIn('Old source (`12`, verify)', str(view.to_components()))
        with patch('cogs.videoscraper.fetch_public', AsyncMock()) as fetch:
            self.assertEqual(await self.cog.run_scraper(1, force=True), (0, 1))
            fetch.assert_not_awaited()
            self.guild.fetch_member.assert_not_awaited()
        verify = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Verify Sources')
        interaction = SimpleNamespace(user=self.actor, guild_id=1,
                                      response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(edit=AsyncMock()))
        self.allowed = False
        await verify.callback(interaction)
        self.assertEqual(await db.fetchone('SELECT operator_id FROM video_scraper_sources WHERE guild_id=?', 1), (0,))
        self.allowed = True
        await verify.callback(interaction)
        self.assertEqual(await db.fetchone('SELECT operator_id FROM video_scraper_sources WHERE guild_id=?', 1), (5,))
        with patch('cogs.videoscraper.fetch_public', AsyncMock(return_value=b'synthetic')):
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))

    async def test_cursor_progresses_after_a_full_nonvideo_page(self):
        self.items = [message(i) for i in range(1, 2001)] + [message(2001, ['https://cdn.example/last.mp4'])]
        with patch('cogs.videoscraper.fetch_public', AsyncMock(return_value=b'synthetic')):
            self.assertEqual(await self.cog.run_scraper(1, force=True), (0, 0))
            self.assertEqual(await self.cog.run_scraper(1, force=True), (1, 0))
        self.target.send.assert_awaited_once()

    async def test_config_panel_buttons_enable_scraper_only_for_the_administrator(self):
        self.guild.name, self.guild.icon = 'Server', None
        self.actor.guild_permissions = discord.Permissions(administrator=True)
        ctx = SimpleNamespace(guild=self.guild, author=self.actor, send=AsyncMock())
        view = await VideoScraperPanel(ctx, self.cog).view()
        enable = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Enable')
        response = SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock())
        interaction = SimpleNamespace(user=self.actor, guild_id=1, response=response,
                                      followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(edit=AsyncMock()))
        await enable.callback(interaction)
        self.assertEqual((await self.cog.config(1))[0], 1)
        response.defer.assert_awaited_once()
        interaction.message.edit.assert_awaited_once()
        other = SimpleNamespace(id=9, guild_permissions=discord.Permissions(administrator=True))
        interaction.user = other
        await enable.callback(interaction)
        response.send_message.assert_awaited_once()
