import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.extrainfo import ExtraInfo


class ExtraInfoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cog = ExtraInfo(SimpleNamespace(intents=SimpleNamespace(presences=False)))
        self.ctx = SimpleNamespace(send=AsyncMock(), author=SimpleNamespace(id=123), channel=SimpleNamespace(id=456), guild=SimpleNamespace(id=789))

    async def test_snowflake_and_colour_validation(self):
        await ExtraInfo.snowflake.callback(self.cog, self.ctx, 0)
        self.assertIn('1420070400000', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await ExtraInfo.color.callback(self.cog, self.ctx, '#FF0080')
        self.assertIn('255, 0, 128', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await ExtraInfo.color.callback(self.cog, self.ctx, '#invalid')
        self.assertIn('six-digit', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_presence_is_not_claimed_when_disabled(self):
        await ExtraInfo.onlinecount.callback(self.cog, self.ctx)
        self.assertIn('not enabled', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_timestamp_and_unicode(self):
        await ExtraInfo.timestamp.callback(self.cog, self.ctx, value='2024-01-01')
        self.assertIn('1704067200', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await ExtraInfo.charinfo.callback(self.cog, self.ctx, value='A😀')
        self.assertIn('U+1F600', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_channel_list_omits_hidden_channels(self):
        visible = SimpleNamespace(name='public', id=1, position=1, category_id=None,
                                  permissions_for=lambda member: SimpleNamespace(view_channel=True))
        hidden = SimpleNamespace(name='private', id=2, position=2, category_id=None,
                                 permissions_for=lambda member: SimpleNamespace(view_channel=False))
        self.ctx.guild = SimpleNamespace(categories=[], channels=[visible, hidden])
        await ExtraInfo.channellist.callback(self.cog, self.ctx)
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('public', text)
        self.assertNotIn('private', text)

    async def test_member_search_and_admin_listing(self):
        permissions = SimpleNamespace(administrator=True, kick_members=True, ban_members=True)
        member = SimpleNamespace(id=5, name='Ada', display_name='Ada', bot=False, guild_permissions=permissions)
        self.ctx.guild = SimpleNamespace(chunked=True, members=[member])
        await ExtraInfo.find.callback(self.cog, self.ctx, query='ad')
        self.assertIn('Ada', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await ExtraInfo.admins.callback(self.cog, self.ctx)
        self.assertIn('Ada', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_join_order_and_ban_permissions(self):
        import datetime
        older = SimpleNamespace(display_name='Old', joined_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc))
        newer = SimpleNamespace(display_name='New', joined_at=datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc))
        self.ctx.guild = SimpleNamespace(chunked=True, members=[older, newer])
        await ExtraInfo.newmembers.callback(self.cog, self.ctx, 2)
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertLess(text.index('New'), text.index('Old'))
        self.assertTrue(ExtraInfo.bans.checks)
