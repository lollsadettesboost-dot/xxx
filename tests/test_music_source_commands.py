import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import wavelink
from cogs.music import Music, parse_music_query


class SourceMusicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.player = SimpleNamespace(current=SimpleNamespace(is_seekable=True, length=90000), position=85000,
                                      seek=AsyncMock(), filters=wavelink.Filters(), set_filters=AsyncMock())
        self.cog = SimpleNamespace(get_player=AsyncMock(return_value=self.player))
        self.cog.seek_relative = MethodType(Music.seek_relative, self.cog)
        self.ctx = SimpleNamespace(send=AsyncMock())

    async def test_recent_excludes_current_and_sends_once(self):
        old = SimpleNamespace(title='Old', uri='https://example.com/old', author='Artist', length=1000)
        current = SimpleNamespace(title='Current', uri='https://example.com/current', author='Artist', length=1000)
        player = SimpleNamespace(current=current, queue=SimpleNamespace(history=[old, current]))
        self.ctx.voice_client = player
        await Music.recent.callback(self.cog, self.ctx)
        output = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Old', output)
        self.assertNotIn('Current', output)
        self.ctx.send.assert_awaited_once()

    async def test_nowplaying_empty_response_does_not_ping(self):
        self.ctx.author = SimpleNamespace(mention='<@3>')
        self.ctx.voice_client = None
        await Music.nowplaying.callback(self.cog, self.ctx)
        sent = self.ctx.send.await_args.kwargs
        self.assertIn('Nothing is playing.', str(sent['view'].to_components()))
        self.assertFalse(sent['allowed_mentions'].users)

    async def test_relative_seek_clamps_to_track_and_restart(self):
        await Music.forward.callback(self.cog, self.ctx, 10)
        self.player.seek.assert_awaited_with(90000)
        await Music.rewind.callback(self.cog, self.ctx, 100)
        self.player.seek.assert_awaited_with(0)
        await Music.replay.callback(self.cog, self.ctx)
        self.player.seek.assert_awaited_with(0)

    async def test_preset_ranges_and_rotation(self):
        await Music.preset.callback(self.cog, self.ctx, 'classical')
        bands = self.player.filters.equalizer.payload
        self.assertTrue(all(-.25 <= band['gain'] <= 1 for band in bands.values()))
        await Music.preset.callback(self.cog, self.ctx, '8d')
        self.assertEqual(self.player.filters.rotation.payload['rotationHz'], .2)
        await Music.preset.callback(self.cog, self.ctx, '8d')
        self.assertEqual(self.player.filters.rotation.payload, {})
        await Music.preset.callback(self.cog, self.ctx, 'clear')
        self.assertIsInstance(self.player.set_filters.await_args.args[0], wavelink.Filters)

    async def test_playnow_inserts_before_queue_and_skips_once(self):
        track = SimpleNamespace(extras=None)
        self.player.queue = SimpleNamespace(put_at=Mock())
        self.player.playing, self.player.paused, self.player.skip = True, False, AsyncMock()
        self.ctx.author = SimpleNamespace(id=3)
        self.cog.kick = AsyncMock()
        with patch('cogs.music.wavelink.Playable.search', new=AsyncMock(return_value=[track])):
            await Music.playnow.callback(self.cog, self.ctx, query='song')
        self.player.queue.put_at.assert_called_once_with(0, track)
        self.player.skip.assert_awaited_once_with(force=True)
        self.ctx.send.assert_awaited_once()

    def test_parse_source_and_queue_position(self):
        self.assertEqual(parse_music_query('song name --src sc --pos 3'), ('song name', 'scsearch', 3))
        self.assertEqual(parse_music_query('song name'), ('song name', None, None))

    async def test_spotify_uses_spotify_search_source(self):
        self.cog.enqueue = AsyncMock()
        await Music.spotify.callback(self.cog, self.ctx, query='artist')
        self.cog.enqueue.assert_awaited_once_with(self.ctx, self.player, 'artist', source='spsearch')

    async def test_search_source_and_position_are_used(self):
        track = SimpleNamespace(extras=None, title='Song', author='Artist', uri='https://example.com/song')
        class Queue:
            def __init__(self):
                self.items = ['existing']
            def __len__(self):
                return len(self.items)
            def put_at(self, index, item):
                self.items.insert(index, item)
        self.player.queue = Queue()
        self.player.guild = SimpleNamespace(id=1)
        self.cog.st = lambda guild_id: {'fair': False}
        user = SimpleNamespace(id=3, mention='<@3>')
        with patch('cogs.music.wavelink.Playable.search', new=AsyncMock(return_value=[track])) as search:
            text, ok = await Music.add_to_queue(self.cog, self.player, 'song', user, 'scsearch', 1)
        search.assert_awaited_once_with('song', source='scsearch')
        self.assertTrue(ok)
        self.assertIs(self.player.queue.items[0], track)
        self.assertIn('Song', text)
