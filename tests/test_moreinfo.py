import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
import discord

from cogs.moreinfo import MoreInfo


class MoreInfoTests(unittest.IsolatedAsyncioTestCase):
    async def test_picperms_uses_selected_visible_channel(self):
        author, bot_member, target = SimpleNamespace(id=1), SimpleNamespace(id=2), SimpleNamespace(id=3)
        def permissions(member):
            if member is target:
                return discord.Permissions(view_channel=True, send_messages=True)
            return discord.Permissions(view_channel=True)
        current = SimpleNamespace(permissions_for=lambda _: discord.Permissions.none())
        selected = SimpleNamespace(permissions_for=permissions)
        ctx = SimpleNamespace(author=author, guild=SimpleNamespace(me=bot_member), channel=current, send=AsyncMock())
        await MoreInfo.picperms.callback(MoreInfo(None), ctx, target, selected)
        payload = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Send Messages', payload)

    async def test_picperms_rejects_hidden_channel(self):
        author, bot_member, target = SimpleNamespace(id=1), SimpleNamespace(id=2), SimpleNamespace(id=3)
        channel = SimpleNamespace(permissions_for=lambda _: discord.Permissions.none())
        ctx = SimpleNamespace(author=author, guild=SimpleNamespace(me=bot_member), channel=channel, send=AsyncMock())
        await MoreInfo.picperms.callback(MoreInfo(None), ctx, target, channel)
        self.assertIn('permission to view', str(ctx.send.await_args.kwargs['view'].to_components()))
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

    async def test_boomer_uses_oldest_human_after_loading_members(self):
        def member(year, uid, bot=False):
            return SimpleNamespace(id=uid, bot=bot, display_name=f'Member {uid}', mention=f'<@{uid}>',
                                   created_at=datetime.datetime(year, 1, 1, tzinfo=datetime.timezone.utc), joined_at=None)
        guild = SimpleNamespace(name='Example', chunked=False, chunk=AsyncMock(),
                                members=[member(2016, 1), member(2015, 2), member(2010, 3, True)])
        ctx = SimpleNamespace(guild=guild, send=AsyncMock())
        await MoreInfo.boomer.callback(MoreInfo(None), ctx)
        guild.chunk.assert_awaited_once_with(cache=True)
        self.assertIn('<@2>', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].users)
