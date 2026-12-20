import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.moreinfo import MoreInfo


class MoreInfoTests(unittest.IsolatedAsyncioTestCase):
    async def test_mutual_only_discloses_shared_cached_servers(self):
        def guild(name, members):
            return SimpleNamespace(name=name, get_member=lambda uid: uid if uid in members else None)
        bot = SimpleNamespace(guilds=[guild('Shared', {1, 2}), guild('Private', {2}), guild('Mine', {1})])
        cog = MoreInfo(bot)
        ctx = SimpleNamespace(author=SimpleNamespace(id=1), send=AsyncMock())
        await MoreInfo.mutual.callback(cog, ctx, SimpleNamespace(id=2))
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Shared', output)
        self.assertNotIn('Private', output)
        self.assertNotIn('Mine', output)

    async def test_identify_outputs_user_data_once(self):
        ctx = SimpleNamespace(send=AsyncMock())
        user = SimpleNamespace(id=123, display_name='Example', bot=False, created_at=datetime.datetime.now(datetime.timezone.utc))
        await MoreInfo.identify.callback(MoreInfo(None), ctx, user)
        ctx.send.assert_awaited_once()
        self.assertIn('123', str(ctx.send.await_args.kwargs['view'].to_components()))
