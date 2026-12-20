import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.lastfm import LastFm


class LastFmSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_top_lists_use_correct_method_and_handle_single_items(self):
        cog = LastFm(None)
        cog.user_of = AsyncMock(return_value='Listener')
        cog.call = AsyncMock(return_value={'toptracks': {'track': {'name': 'Track', 'artist': {'name': 'Artist'}, 'playcount': '5'}}})
        ctx = SimpleNamespace(send=AsyncMock())
        await LastFm.toptracks.callback(cog, ctx)
        cog.call.assert_awaited_once_with('user.gettoptracks', user='Listener', limit=10)
        self.assertIn('Track', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.assertIn('Artist', str(ctx.send.await_args.kwargs['view'].to_components()))
        ctx.send.assert_awaited_once()

    async def test_missing_account_does_not_call_provider(self):
        cog = LastFm(None)
        cog.user_of = AsyncMock(return_value=None)
        cog.call = AsyncMock()
        await LastFm.topalbums.callback(cog, SimpleNamespace(send=AsyncMock()))
        cog.call.assert_not_awaited()
