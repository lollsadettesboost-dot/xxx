import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cogs.sourceroleplay import SourceRoleplay


class SourceRoleplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_gif_and_fallback_send_one_response(self):
        response = SimpleNamespace(status=200, json=AsyncMock(return_value={'results': [{'url': 'https://example.com/a.gif'}]}))
        # Async context manager methods are looked up on the type.
        class Request:
            async def __aenter__(self):
                return response
            async def __aexit__(self, *args):
                return False
        cog = SourceRoleplay(SimpleNamespace(get_command=lambda name: object()))
        cog.session = SimpleNamespace(get=Mock(return_value=Request()))
        ctx = SimpleNamespace(author=SimpleNamespace(display_name='Alice'), send=AsyncMock(), guild=SimpleNamespace(), channel=SimpleNamespace(is_nsfw=lambda: False))
        await cog.action(ctx, 'highfive', None)
        ctx.send.assert_awaited_once()
        self.assertIn('https://example.com/a.gif', str(ctx.send.await_args.kwargs['view'].to_components()))
        response.status = 404
        ctx.send.reset_mock()
        await cog.action(ctx, 'highfive', None)
        ctx.send.assert_awaited_once()
        self.assertIn('high fives', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_age_restricted_action_is_not_fetched_in_public_channel(self):
        cog = SourceRoleplay(SimpleNamespace(get_command=lambda name: object()))
        cog.session = SimpleNamespace(get=Mock())
        ctx = SimpleNamespace(author=SimpleNamespace(display_name='Alice'), send=AsyncMock(), guild=SimpleNamespace(), channel=SimpleNamespace(is_nsfw=lambda: False))
        await cog.action(ctx, 'sex', None)
        cog.session.get.assert_not_called()
        ctx.send.assert_awaited_once()
