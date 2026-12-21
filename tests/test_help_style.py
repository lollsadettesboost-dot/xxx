import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from cogs.errors import Errors
from cogs.help import (HELP_ACCENT, CategorySelect, CommandCloseButton, CommandJumpButton, CommandNavButton, DetailToggle, SearchButton, UsageHelpButton,
                       category_view, command_categories, command_view, main_panel, show_usage, usage_view)
from utils.ui import ACCENT, error, success
from utils import emojis as E


def contents(view):
    return str(view.to_components())


def children(view, type_):
    return [item for item in view.walk_children() if isinstance(item, type_)]


class HelpStyleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = commands.Bot(command_prefix='!', intents=discord.Intents.none(), help_command=None)
        self.bot._connection.user = SimpleNamespace(display_avatar=SimpleNamespace(url='https://example.com/avatar.png'))

        @commands.group(name='ban', invoke_without_command=True,
                        extras={'perm': 'Ban Members', 'usage': 'ban <@user> [reason]'})
        async def ban(ctx, user: str):
            """Ban a user."""

        @ban.command(name='hard')
        async def hard(ctx, user: str):
            """Permanently ban a user."""

        @commands.command(name='unlisted')
        async def unlisted(ctx):
            pass

        @commands.command(name='hidden', hidden=True)
        async def hidden(ctx):
            pass

        self.bot.add_command(ban)
        self.bot.add_command(unlisted)
        self.bot.add_command(hidden)
        self.ctx = SimpleNamespace(bot=self.bot, prefix='!', clean_prefix='!', command=ban,
                                   author=SimpleNamespace(id=42, mention='<@42>'), send=AsyncMock())

    async def asyncTearDown(self):
        await self.bot.close()

    async def test_home_and_categories_list_registered_commands_and_actual_counts(self):
        panel = main_panel(self.ctx)
        payload = contents(panel)
        self.assertIn('liability', payload)
        self.assertIn('Commands · `3`', payload)
        self.assertIn('Prefix · `!`', payload)
        self.assertIn('attachment://banner_help.png', payload)
        self.assertIn('Developed by [l](https://discord.gg/sensual)', payload)
        self.assertIn('[Support](https://discord.gg/sensual)', payload)
        self.assertNotIn('[Website]', payload)
        self.assertIn('> -# Commands · `3`', payload)
        self.assertIn('Experience the ultimate Discord bot', payload)
        self.assertEqual(len(children(panel, SearchButton)), 0)
        self.assertEqual(panel.children[0].accent_colour, HELP_ACCENT)
        self.assertEqual(HELP_ACCENT, ACCENT)
        select = children(panel, CategorySelect)[0]
        self.assertLessEqual(len(select.options), 25)
        self.assertEqual(next(x for x in select.options if x.value == 'Moderation').description, '2 commands')
        self.assertIn('`ban`', contents(category_view(self.ctx, 'Moderation')))
        self.assertIn('`unlisted`', contents(category_view(self.ctx, 'Utility')))
        self.assertNotIn('`hidden`', contents(category_view(self.ctx, 'Utility')))
        self.assertEqual([x.value for x in select.options], [
            'Home', 'General', 'Information', 'Moderation', 'Server', 'Utility', 'Socials',
            'Last.fm', 'Security', 'Fun', 'Economy', 'Voice', 'Manipulation', 'Music'])
        self.assertEqual(sum(len(v) for v in command_categories(self.bot).values()), 2)

    async def test_categories_have_no_search_button(self):
        self.assertEqual(children(category_view(self.ctx, 'Moderation'), SearchButton), [])

    async def test_help_invite_uses_the_configured_bot_url(self):
        with patch('cogs.help.INVITE_URL', 'https://discord.com/oauth2/authorize?client_id=123&scope=bot'):
            self.assertIn('[Invite](https://discord.com/oauth2/authorize?client_id=123&scope=bot)',
                          contents(main_panel(self.ctx)))

    async def test_missing_argument_card_and_private_help_button(self):
        parameter = self.ctx.command.clean_params['user']
        self.ctx.cog = None
        await Errors(self.bot).on_command_error(self.ctx, commands.MissingRequiredArgument(parameter))
        view = self.ctx.send.await_args.kwargs['view']
        payload = contents(view)
        self.assertIn('<@42> · You need to provide `user`', payload)
        self.assertIn('**Usage** `!ban (user) [reason]`', payload)
        self.assertIn('Example:', payload)
        button = children(view, UsageHelpButton)[0]
        interaction = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock())
        await button.callback(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.assertIn('Ban Members', contents(interaction.edit_original_response.await_args.kwargs['view']))

    async def test_capture_usage_places_syntax_below_separator(self):
        self.ctx.command.extras.update(capture_usage=True, missing_names={'user': 'member'},
                                       usage='kick <member> [reason]', example='kick @user some text')
        payload = contents(usage_view(self.ctx, missing='user'))
        self.assertIn('You need to provide `member`', payload)
        self.assertIn('Usage · `!kick (member) [reason]`', payload)
        self.assertIn('Example · `!kick @user some text`', payload)
        self.assertEqual(children(usage_view(self.ctx, missing='user'), UsageHelpButton), [])

    async def test_detail_toggles_and_navigation_use_valid_emoji(self):
        command = self.ctx.command
        command.extras['flags'] = {'--time <duration>': 'Unban automatically.'}
        view = command_view(self.ctx, command)
        toggles = children(view, DetailToggle)
        self.assertEqual(len(toggles), 2)
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await toggles[1].callback(interaction)
        self.assertIn('`--time <duration>` Unban automatically.',
                      contents(interaction.response.edit_message.await_args.kwargs['view']))
        emojis = [str(item.emoji) for item in view.walk_children() if isinstance(item, discord.ui.Button)]
        self.assertNotIn('☰', emojis)
        self.assertNotIn('✕', emojis)
        row = next(item for item in view.walk_children() if isinstance(item, discord.ui.ActionRow))
        self.assertEqual(len(row.children), 4)
        usage = contents(usage_view(self.ctx, missing='user'))
        self.assertIn('!ban (user) [reason] [--flags]', usage)

    async def test_bad_arguments_and_manual_usage_remain_actionable(self):
        self.ctx.cog = None
        await Errors(self.bot).on_command_error(self.ctx, commands.BadArgument('invalid'))
        self.assertIn('check the arguments', contents(self.ctx.send.await_args.kwargs['view']))
        await show_usage(self.ctx)
        self.assertIn('command usage', contents(self.ctx.send.await_args.kwargs['view']))

    async def test_details_navigate_subcommands_and_protect_public_controls(self):
        view = command_view(self.ctx, self.ctx.command)
        self.assertIn('Page 1/2', contents(view))
        self.assertIn('Syntax: !ban <@user> [reason]', contents(view))
        next_button = children(view, CommandNavButton)[1]
        interaction = SimpleNamespace(user=SimpleNamespace(id=42), response=SimpleNamespace(edit_message=AsyncMock()))
        await next_button.callback(interaction)
        self.assertIn('ban hard', contents(interaction.response.edit_message.await_args.kwargs['view']))
        other = SimpleNamespace(user=SimpleNamespace(id=99), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(other))
        self.assertTrue(other.response.send_message.await_args.kwargs['ephemeral'])

    async def test_jump_modal_selects_and_searches_command_pages(self):
        view = command_view(self.ctx, self.ctx.command)
        button = children(view, CommandJumpButton)[0]
        interaction = SimpleNamespace(user=SimpleNamespace(id=42), response=SimpleNamespace(send_modal=AsyncMock(),
                                                                                             edit_message=AsyncMock(),
                                                                                             send_message=AsyncMock()))
        await button.callback(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertEqual(modal.title, 'Jump to page')
        self.assertEqual([option.label for option in modal.page.options], ['Page 1', 'Page 2'])
        modal.search._value = 'hard'
        await modal.on_submit(interaction)
        self.assertIn('ban hard', contents(interaction.response.edit_message.await_args.kwargs['view']))
        other = SimpleNamespace(user=SimpleNamespace(id=99), response=SimpleNamespace(send_message=AsyncMock()))
        await modal.on_submit(other)
        other.response.send_message.assert_awaited_once()

    async def test_category_selection_is_private_and_close_deletes_message(self):
        select = children(main_panel(self.ctx), CategorySelect)[0]
        select._values = ['Moderation']
        interaction = SimpleNamespace(message=SimpleNamespace(flags=SimpleNamespace(ephemeral=False)),
                                      response=SimpleNamespace(send_message=AsyncMock()))
        await select.callback(interaction)
        self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])
        self.assertIn('`ban`', contents(interaction.response.send_message.await_args.kwargs['view']))
        close = children(command_view(self.ctx, self.ctx.command), CommandCloseButton)[0]
        interaction = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()),
                                      message=SimpleNamespace(delete=AsyncMock()))
        await close.callback(interaction)
        interaction.response.defer.assert_awaited_once()
        interaction.message.delete.assert_awaited_once()

    async def test_shared_feedback_preserves_custom_emoji_and_message(self):
        from utils import emojis
        self.assertIn(f'{emojis.TICK} · Saved', contents(success('Saved')))
        self.assertIn(f'{emojis.CROSS} · Failed', contents(error('Failed')))
        self.assertEqual(success('Saved').to_components()[0]['accent_color'], 0x93DA6F)
        self.assertEqual(error('Failed').to_components()[0]['accent_color'], 0xDC5260)

    async def test_custom_interface_emoji_are_used_in_their_screenshot_locations(self):
        values = {attr: f'<:liability_{slot}:{100000000000000000 + i}>'
                  for i, (slot, attr) in enumerate(E.UI_SLOTS.items())}
        with patch.multiple(E, **values):
            panel = main_panel(self.ctx)
            for attr in ('UI_PREFIX', 'UI_COMMANDS', 'UI_MODULES', 'UI_HELP'):
                self.assertNotIn(values[attr], contents(panel))
            options = {option.value: str(option.emoji) for option in children(panel, CategorySelect)[0].options}
            for category, attr in {
                'Home': 'UI_GRID', 'General': 'UI_HOME', 'Information': 'UI_INFORMATION',
                'Moderation': 'UI_MODERATION', 'Server': 'UI_SERVER', 'Utility': 'UI_UTILITY',
                'Socials': 'UI_SOCIALS', 'Security': 'UI_SECURITY', 'Fun': 'UI_FUN',
                'Economy': 'UI_ECONOMY', 'Voice': 'UI_VOICE', 'Manipulation': 'UI_MANIPULATION',
                'Music': 'UI_MUSIC',
            }.items():
                self.assertEqual(options[category], values[attr])
            self.assertIn(values['UI_MODERATION'], contents(category_view(self.ctx, 'Moderation')))
            detail = contents(command_view(self.ctx, self.ctx.command))
            for attr in ('UI_ALIASES', 'UI_PARAMETERS', 'UI_PERMISSIONS'):
                self.assertIn(values[attr], detail)
            await show_usage(self.ctx, missing='user')
            usage = self.ctx.send.await_args.kwargs['view']
            self.assertIn(values['UI_WARNING'], contents(usage))
            self.assertEqual(str(children(usage, UsageHelpButton)[0].emoji), values['UI_HELP'])
            buttons = children(command_view(self.ctx, self.ctx.command), discord.ui.Button)
            for attr in ('UI_PREVIOUS', 'UI_NEXT', 'UI_PAGE_JUMP', 'UI_CLOSE'):
                self.assertIn(values[attr], [str(button.emoji) for button in buttons])
