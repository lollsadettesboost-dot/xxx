import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.twitterfeed import TwitterFeed, TwitterFeedPanel, feed_url, parse_feed
from utils import db


def rss(*items):
    return ('<rss><channel>' + ''.join(f'<item><title>{title}</title><link>https://x.com/person/status/{ident}</link>'
                                       f'<guid>https://x.com/person/status/{ident}</guid><description>{title}</description></item>'
                                       for ident, title in items) + '</channel></rss>').encode()


class FeedParsingTests(unittest.TestCase):
    def test_rejects_xml_entities_and_non_twitter_links(self):
        with self.assertRaises(ValueError):
            parse_feed(b'<!DOCTYPE rss [<!ENTITY x "boom">]><rss/>')
        with self.assertRaises(ValueError):
            parse_feed('<!DOCTYPE rss [<!ENTITY x "boom">]><rss/>'.encode('utf-16'))
        self.assertEqual(parse_feed(b'<rss><item><link>https://example.com/status/1</link></item></rss>'), [])
        with self.assertRaises(ValueError):
            parse_feed(b'<html><body>error</body></html>')

    def test_requested_reply_and_retweet_options_are_sent_to_rsshub(self):
        self.assertEqual(feed_url('https://example.com/', 'person'), 'https://example.com/twitter/user/person')
        self.assertEqual(feed_url('https://example.com', 'person', True, False),
                         'https://example.com/twitter/user/person/includeReplies=0&includeRts=1')
        self.assertEqual(feed_url('https://example.com', 'person', False, True),
                         'https://example.com/twitter/user/person/includeReplies=1&includeRts=0')

    def test_extracts_media_from_rss_description(self):
        feed = (b'<rss><item><link>https://x.com/person/status/2</link>'
                b'<description><![CDATA[Hello<img src="https://pbs.twimg.com/test.jpg">]]></description></item></rss>')
        item = parse_feed(feed)[0]
        self.assertEqual(item['media'], ['https://pbs.twimg.com/test.jpg'])
        self.assertEqual(item['text'], 'Hello')


class TwitterFeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.channel = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(get_channel=lambda _: self.channel)
        async def wait():
            await asyncio.Event().wait()
        self.cog = TwitterFeed(SimpleNamespace(get_guild=lambda _: guild, wait_until_ready=wait))
        await self.cog.cog_load()
        await self.cog.set_field(1, 'target_id', 2)
        await db.execute('INSERT INTO twitter_accounts (guild_id, username) VALUES (?, ?)', 1, 'person')

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await asyncio.sleep(0)
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_feed_panel_enables_existing_configuration_and_checks_owner(self):
        author = SimpleNamespace(id=5, guild_permissions=discord.Permissions(administrator=True))
        guild = SimpleNamespace(id=1, name='Server', icon=None)
        ctx = SimpleNamespace(guild=guild, author=author, send=AsyncMock())
        view = await TwitterFeedPanel(ctx, self.cog).view()
        enable = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Enable')
        response = SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock())
        interaction = SimpleNamespace(user=author, guild_id=1, response=response,
                                      followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(edit=AsyncMock()))
        await enable.callback(interaction)
        self.assertEqual((await self.cog.config(1))[0], 1)
        interaction.message.edit.assert_awaited_once()
        interaction.user = SimpleNamespace(id=6, guild_permissions=discord.Permissions(administrator=True))
        await enable.callback(interaction)
        response.send_message.assert_awaited_once()

    async def test_first_run_seeds_cursor_then_posts_new_items_once(self):
        with patch('cogs.twitterfeed.fetch_public', AsyncMock(side_effect=[rss((10, 'old')), rss((10, 'old'), (11, 'RT @someone'), (12, 'new')), rss((12, 'new'))])):
            self.assertEqual(await self.cog.run_feed(1, force=True), (0, 0))
            self.assertEqual(await self.cog.run_feed(1, force=True), (1, 0))
            self.assertEqual(await self.cog.run_feed(1, force=True), (0, 0))
        self.channel.send.assert_awaited_once()
        self.assertFalse(self.channel.send.await_args.kwargs['allowed_mentions'].everyone)
        self.assertEqual((await db.fetchone('SELECT cursor FROM twitter_accounts WHERE guild_id=? AND username=?', 1, 'person'))[0], '12')

    async def test_check_feed_does_not_post_or_update_cursor(self):
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())
        with patch('cogs.twitterfeed.fetch_public', AsyncMock(return_value=rss((10, 'old')))):
            await TwitterFeed.check.callback(self.cog, ctx)
        self.assertIn('Feed reachable', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.channel.send.assert_not_awaited()
        self.assertIsNone((await db.fetchone('SELECT cursor FROM twitter_accounts WHERE guild_id=? AND username=?', 1, 'person'))[0])

    async def test_failed_send_does_not_advance_cursor_and_can_be_retried(self):
        await db.execute('UPDATE twitter_accounts SET cursor=? WHERE guild_id=?', '10', 1)
        failure = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        self.channel.send.side_effect = [failure, None]
        with patch('cogs.twitterfeed.fetch_public', AsyncMock(return_value=rss((11, 'new')))):
            self.assertEqual(await self.cog.run_feed(1, force=True), (0, 1))
            self.assertEqual((await db.fetchone('SELECT cursor FROM twitter_accounts WHERE guild_id=?', 1))[0], '10')
            self.assertEqual(await self.cog.run_feed(1, force=True), (1, 0))
        self.assertEqual((await db.fetchone('SELECT cursor FROM twitter_accounts WHERE guild_id=?', 1))[0], '11')

    async def test_target_change_during_fetch_stops_old_destination(self):
        await self.cog.set_field(1, 'enabled', 1)
        await db.execute('UPDATE twitter_accounts SET cursor=? WHERE guild_id=?', '10', 1)
        async def fetch(*args, **kwargs):
            await self.cog.set_field(1, 'target_id', 3)
            return rss((11, 'new'))
        with patch('cogs.twitterfeed.fetch_public', fetch):
            self.assertEqual(await self.cog.run_feed(1), (0, 0))
        self.channel.send.assert_not_awaited()
