import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord import ui

from cogs.automod import Automod
from cogs.misc import Misc
from cogs.moderation import Moderation, SnipeView
from cogs.utility import Utility, info_view


def payload(view):
    return str(view.to_components())


class VisualRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_automod_config_handles_missing_and_saved_settings(self):
        source = SimpleNamespace(configs={})
        cog = Automod(SimpleNamespace(get_cog=lambda name: source if name == 'SourceFilter' else None))
        cog.cfg = AsyncMock(return_value=None)
        author = SimpleNamespace(id=42, mention='<@42>')
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), author=author, send=AsyncMock())
        await Automod.am_config.callback(cog, ctx)
        self.assertIn('No filters are currently configured', payload(ctx.send.await_args.kwargs['view']))
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].everyone)
        cog.cfg.return_value = {'enabled': True, 'modules': ['link'], 'punishment': 'kick'}
        source.configs[1] = {'enabled': True, 'spam': True}
        await Automod.am_config.callback(cog, ctx)
        text = payload(ctx.send.await_args.kwargs['view'])
        self.assertIn('Anti Link', text)
        self.assertIn('spam', text)
        self.assertIn('kick', text)
        self.assertTrue(Automod.am_config.checks)

    async def test_snipes_show_history_and_check_permission_on_navigation(self):
        cog = Moderation(SimpleNamespace())
        author = SimpleNamespace(id=2, display_name='Name', display_avatar=SimpleNamespace(url='https://example.com/a.png'), bot=False)
        channel = SimpleNamespace(id=3)
        def message(text):
            return SimpleNamespace(author=author, channel=channel, guild=object(), content=text,
                                   attachments=[], mentions=[], role_mentions=[])
        with patch('cogs.moderation.time.time', side_effect=[100, 110, 120]):
            await cog.on_message_delete(message('first @everyone'))
            await cog.on_message_delete(message('second'))
            await cog.on_message_edit(message('old'), message('new'))
        ctx = SimpleNamespace(channel=channel, author=SimpleNamespace(id=42), send=AsyncMock())
        await Moderation.snipe.callback(cog, ctx)
        view = ctx.send.await_args.kwargs['view']
        self.assertIn('second', payload(view))
        self.assertIn('1/2 messages', payload(view))
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].everyone)
        next_button = [item for item in view.walk_children() if isinstance(item, ui.Button)][1]
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await next_button.callback(interaction)
        self.assertIn('first', payload(interaction.response.edit_message.await_args.kwargs['view']))
        denied = SimpleNamespace(user=SimpleNamespace(id=42), channel_id=3,
                                 channel=SimpleNamespace(permissions_for=lambda _: discord.Permissions.none()),
                                 response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        cog.snipes.pop(3)
        self.assertIn('nothing to snipe', payload(SnipeView(ctx, cog)).lower())
        await Moderation.editsnipe.callback(cog, ctx)
        edited = payload(ctx.send.await_args.kwargs['view'])
        self.assertIn('old', edited)
        self.assertIn('new', edited)
        self.assertIn('1/1 edits', edited)
        self.assertIn('s', Moderation.snipe.aliases)
        self.assertTrue(Moderation.snipe.checks)

    async def test_avatar_buttons_and_user_info_sections(self):
        avatar = SimpleNamespace(url='https://example.com/avatar.png')
        avatar.with_size = Mock(return_value=avatar)
        user = SimpleNamespace(id=23, display_name='Example', display_avatar=avatar, bot=False,
                               created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc))
        bot = SimpleNamespace(fetch_user=AsyncMock(return_value=SimpleNamespace(banner=None)))
        ctx = SimpleNamespace(author=SimpleNamespace(id=42), send=AsyncMock())
        await Utility.avatar.callback(Utility(bot), ctx, user)
        view = ctx.send.await_args.kwargs['view']
        self.assertIn('Avatar', payload(view))
        self.assertIn('Download', payload(view))
        banner = next(item for item in view.walk_children() if isinstance(item, ui.Button) and item.label == 'Banner')
        interaction = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock())
        await banner.callback(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.assertIn('does not have a banner', payload(interaction.edit_original_response.await_args.kwargs['view']))
        await Utility.userinfo.callback(Utility(bot), ctx, user)
        view = ctx.send.await_args.kwargs['view']
        for text in ('Created', 'Roles', 'About', 'Assets', '23'):
            self.assertIn(text, payload(view))
        controls = [item for item in view.walk_children() if isinstance(item, ui.Button) and item.emoji]
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await controls[1].callback(interaction)
        self.assertIn('**Bot:** No', payload(interaction.response.edit_message.await_args.kwargs['view']))
        self.assertFalse(interaction.response.edit_message.await_args.kwargs['allowed_mentions'].roles)
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await controls[2].callback(interaction)
        expanded = interaction.response.edit_message.await_args.kwargs['view']
        labels = [item.label for item in expanded.walk_children() if isinstance(item, ui.Button)]
        self.assertIn('Avatar', labels)
        self.assertIn('Banner', labels)
        self.assertIn('Profile', labels)
        other = SimpleNamespace(user=SimpleNamespace(id=99), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(other))

    async def test_information_and_image_cards_keep_their_content(self):
        embed = discord.Embed(title='Server', description='Description', url='https://example.com', color=0x123456)
        embed.set_thumbnail(url='https://example.com/icon.png')
        embed.set_image(url='https://example.com/banner.png')
        embed.add_field(name='Owner', value='<@42>')
        embed.add_field(name='Members', value='123')
        view = info_view(embed)
        card = payload(view)
        for value in ('Server', 'Description', 'Owner', '<@42>', 'Members', '123', 'icon.png', 'banner.png'):
            self.assertIn(value, card)
        self.assertIn('[Server](https://example.com)', card)
        self.assertEqual(view.children[0].accent_colour.value, 0x123456)
        ctx = SimpleNamespace(send=AsyncMock())
        await Utility(SimpleNamespace())._image(ctx, 'Banner', 'https://example.com/banner.png')
        card = payload(ctx.send.await_args.kwargs['view'])
        self.assertIn('Download', card)
        self.assertIn('https://example.com/banner.png', card)

    async def test_github_information_uses_shared_card_and_keeps_link(self):
        cog = Misc(SimpleNamespace())
        cog.jget = AsyncMock(return_value={'login': 'example', 'name': 'Example', 'html_url': 'https://github.com/example',
                                           'bio': 'Profile', 'public_repos': 2, 'followers': 3, 'following': 4,
                                           'avatar_url': 'https://example.com/avatar.png'})
        ctx = SimpleNamespace(send=AsyncMock())
        await Misc.github.callback(cog, ctx, target='example')
        card = payload(ctx.send.await_args.kwargs['view'])
        for value in ('Example', 'https://github.com/example', 'Profile', 'Repos', 'Followers', 'Following'):
            self.assertIn(value, card)
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].everyone)
