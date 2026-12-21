import datetime
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from cogs.extrainfo import ExtraInfo
from cogs.moderation import mod_done
from cogs.utility import AboutView, Utility, bot_info_view
from utils.pagination import PageJump, ResultsView
from utils import emojis as E
from utils.ui import ACCENT


class CommandCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.author = SimpleNamespace(id=5, mention='<@5>')
        self.guild = SimpleNamespace(id=10, name='Example server')
        self.ctx = SimpleNamespace(author=self.author, guild=self.guild, send=AsyncMock())

    async def test_bans_list_includes_ids_and_paginates_without_pinging(self):
        async def bans(*, limit):
            self.assertEqual(limit, 20)
            for number in range(12):
                yield SimpleNamespace(user=SimpleNamespace(id=100 + number, name=f'user{number}'), reason='reason @everyone')
        self.guild.bans = bans
        await ExtraInfo.bans.callback(ExtraInfo(SimpleNamespace()), self.ctx)
        args = self.ctx.send.await_args.kwargs
        view = args['view']
        self.assertIsInstance(view, ResultsView)
        self.assertEqual(view.to_components()[0]['accent_color'], ACCENT)
        self.assertEqual(view.pages, 2)
        self.assertIn('`100`', str(view.to_components()))
        self.assertFalse(args['allowed_mentions'].everyone)
        denied = SimpleNamespace(user=SimpleNamespace(id=99), guild_id=10,
                                 permissions=SimpleNamespace(ban_members=True),
                                 response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        denied.user = self.author
        denied.permissions.ban_members = False
        self.assertFalse(await view.interaction_check(denied))
        denied.permissions.ban_members = True
        denied.response.edit_message = AsyncMock()
        denied.response.send_modal = AsyncMock()
        self.assertTrue(await view.interaction_check(denied))
        controls = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        self.assertEqual(str(controls[2].emoji), str(E.UI_PAGE_JUMP))
        await controls[1].callback(denied)
        self.assertIn('`110`', str(view.to_components()))
        self.assertNotIn('`100`', str(view.to_components()))
        await controls[2].callback(denied)
        modal = denied.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, PageJump)
        modal.page._values = ['0']
        await modal.on_submit(denied)
        self.assertEqual(view.page, 0)

    async def test_page_modal_supports_large_lists_and_rechecks_permissions(self):
        allowed = AsyncMock(return_value=True)
        change = AsyncMock()
        modal = PageJump(page=29, pages=30, allowed=allowed, change_page=change,
                         search_items=[f'entry {i}' for i in range(1, 31)])
        self.assertEqual(len(modal.page.options), 25)
        self.assertTrue(modal.page.options[-1].default)
        interaction = SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        modal.search._value = '26'
        await modal.on_submit(interaction)
        change.assert_awaited_once_with(interaction, 25)
        allowed.return_value = False
        await modal.on_submit(interaction)
        change.assert_awaited_once()

    async def test_audit_preserves_permission_checks_and_shows_id_and_time(self):
        async def audit_logs(*, limit):
            self.assertEqual(limit, 7)
            for index in range(7):
                yield SimpleNamespace(action=discord.AuditLogAction.channel_create,
                                      target=SimpleNamespace(id=200 + index, name=f'channel{index}'),
                                      user=SimpleNamespace(mention='<@50>'),
                                      created_at=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc))
        self.guild.audit_logs = audit_logs
        self.assertTrue(Utility.audit.checks)
        await Utility.audit.callback(Utility(SimpleNamespace()), self.ctx, 7)
        args = self.ctx.send.await_args.kwargs
        self.assertEqual(args['view'].pages, 2)
        self.assertIn('`200`', str(args['view'].to_components()))
        self.assertIn('<t:1704067200:R>', str(args['view'].to_components()))
        self.assertFalse(args['allowed_mentions'].users)

    async def test_about_uses_real_values_and_ping_keeps_database_measurement(self):
        bot = SimpleNamespace(guilds=[SimpleNamespace(member_count=42)], latency=0.027,
                              user=SimpleNamespace(name='liability', created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
                                                   display_avatar=SimpleNamespace(url='https://example.com/avatar.png')),
                              walk_commands=lambda: iter([1, 2, 3]))
        self.ctx.bot = bot
        card = AboutView(SimpleNamespace(started=time.time()), self.ctx).build('about').to_components()
        self.assertEqual(card[0]['accent_color'], ACCENT)
        text = str(card)
        self.assertIn('`3` registered commands', text)
        self.assertIn('`42`', text)
        self.assertIn('`27ms`', text)
        with patch('cogs.utility.db.fetchone', AsyncMock(return_value=(1,))), patch.dict('os.environ', {'STATUS_URL': ''}):
            await Utility.ping.callback(Utility(bot), self.ctx)
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('`27ms`', text)
        self.assertIn('database', text)

    async def test_membercount_does_not_present_incomplete_cache_as_total(self):
        self.guild.member_count = 100
        self.guild.members = [SimpleNamespace(bot=True), SimpleNamespace(bot=False)]
        self.guild.chunked = False
        await Utility.membercount.callback(Utility(SimpleNamespace()), self.ctx)
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('# 100', text)
        self.assertIn('cached bots', text)
        self.assertIn('incomplete', text)
        self.guild.chunked = True
        await Utility.membercount.callback(Utility(SimpleNamespace()), self.ctx)
        self.assertIn('1 bots', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_membercount_only_shows_presence_with_intent(self):
        self.guild.member_count = 2
        self.guild.members = [SimpleNamespace(bot=False, status=discord.Status.online),
                              SimpleNamespace(bot=True, status=discord.Status.offline)]
        self.guild.chunked = True
        self.ctx.bot = SimpleNamespace(intents=SimpleNamespace(presences=False))
        await Utility.membercount.callback(Utility(SimpleNamespace()), self.ctx)
        self.assertIn('Unavailable online', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.ctx.bot.intents.presences = True
        await Utility.membercount.callback(Utility(SimpleNamespace()), self.ctx)
        output = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('1 online', output)
        self.assertIn('1 offline', output)

    async def test_membercount_fetches_approximate_presence_without_intent(self):
        self.guild.member_count = 100
        self.guild.members = [SimpleNamespace(bot=True), SimpleNamespace(bot=False)]
        self.guild.chunked = True
        self.ctx.bot = SimpleNamespace(intents=SimpleNamespace(presences=False),
                                       fetch_guild=AsyncMock(return_value=SimpleNamespace(
                                           approximate_presence_count=25, approximate_member_count=100)))
        await Utility.membercount.callback(Utility(self.ctx.bot), self.ctx)
        self.ctx.bot.fetch_guild.assert_awaited_once_with(10, with_counts=True)
        view = self.ctx.send.await_args.kwargs['view']
        output = str(view.to_components())
        self.assertIn('# 100', output)
        self.assertIn('25 online', output)
        self.assertIn('75 offline', output)
        self.assertIn('approximate', output)
        self.assertFalse(self.ctx.send.await_args.kwargs['allowed_mentions'].users)
        self.assertEqual([item['type'] for item in view.to_components()[0]['components']], [10, 14, 10])

    async def test_membercount_handles_failed_fetch_and_incomplete_cache(self):
        self.guild.member_count = 100
        self.guild.members = [SimpleNamespace(bot=True)]
        self.guild.chunked = False
        self.ctx.bot = SimpleNamespace(intents=SimpleNamespace(presences=False),
                                       fetch_guild=AsyncMock(side_effect=OSError('offline')))
        await Utility.membercount.callback(Utility(self.ctx.bot), self.ctx)
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Unavailable online', text)
        self.assertIn('Unavailable offline', text)
        self.assertIn('1 cached bots', text)

    async def test_botinfo_matches_compact_card_and_preserves_about_menu(self):
        bot = SimpleNamespace(guilds=[SimpleNamespace(member_count=42)], latency=0.027, shard_count=1,
                              user=SimpleNamespace(name='liability', created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
                                                   display_avatar=SimpleNamespace(url='https://example.com/avatar.png')),
                              walk_commands=lambda: iter([1, 2, 3]))
        with patch('cogs.utility.SOURCE_URL', 'https://example.com/source'), patch.dict('os.environ', {'WEBSITE_URL': ''}):
            view = bot_info_view(SimpleNamespace(started=time.time()), bot)
        text = str(view.to_components())
        self.assertIn('3` commands across `1` shard', text)
        self.assertIn('**Users** `42`', text)
        self.assertIn('**Clusters** Unavailable', text)
        self.assertNotIn('registered commands', text)
        self.assertFalse(any(isinstance(item, discord.ui.Select) for item in view.walk_children()))
        buttons = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        self.assertEqual([item.label for item in buttons], ['Support', 'Website'])
        self.assertEqual(buttons[1].url, 'https://example.com/source')
        self.ctx.bot = bot
        self.assertTrue(any(isinstance(item, discord.ui.Select) for item in
                            AboutView(SimpleNamespace(started=time.time()), self.ctx).build('about').walk_children()))

    async def test_missing_banner_keeps_avatar_and_info_controls(self):
        asset = SimpleNamespace(with_size=lambda _: SimpleNamespace(url='https://example.com/avatar.png'))
        user = SimpleNamespace(id=5, name='test', display_name='test', display_avatar=asset, banner=None)
        bot = SimpleNamespace(fetch_user=AsyncMock(return_value=user))
        await Utility.banner.callback(Utility(bot), self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertIn('<@5> · test does not have a banner', str(view.to_components()))
        labels = [x.label for x in view.walk_children() if isinstance(x, discord.ui.Button)]
        self.assertEqual(labels, ['Avatar', 'User info'])
        denied = SimpleNamespace(user=SimpleNamespace(id=6), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))

    async def test_invite_and_vote_use_capture_layout(self):
        bot = SimpleNamespace(user=SimpleNamespace(id=123, name='liability',
                                                   display_avatar=SimpleNamespace(url='https://example.com/avatar.png')))
        cog = Utility(bot)
        await Utility.invite.callback(cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertEqual([item['type'] for item in view.to_components()[0]['components']], [9, 1])
        self.assertEqual([item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)], ['Invite'])
        await Utility.vote.callback(cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertEqual([item['type'] for item in view.to_components()[0]['components']], [9, 1])
        self.assertEqual([item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)], ['Vote on top.gg'])

    async def test_permissions_use_real_enabled_flags_and_page_them(self):
        member = SimpleNamespace(name='Example', guild_permissions=[('kick_members', True), ('ban_members', False)])
        await Utility.permissions.callback(Utility(SimpleNamespace()), self.ctx, member)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertIsInstance(view, ResultsView)
        self.assertIn('Kick Members', str(view.to_components()))
        self.assertNotIn('Ban Members', str(view.to_components()))

    async def test_moderation_card_preserves_reason_and_delivery_status(self):
        card = mod_done('Member was removed.', 'Example reason', False).to_components()[0]
        self.assertEqual(card['accent_color'], 0x93DA6F)
        self.assertIn('Example reason', str(card))
        self.assertIn('Could not notify member', str(card))
