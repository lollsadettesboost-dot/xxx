import asyncio
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from discord import ui

from cogs.automation import Automation, AutoReactView
from cogs.externaltools import ExternalTools, ImageSearchView
from cogs.misc import AfkView, Misc
from cogs.tickets import Tickets
from utils import db


def payload(view):
    return str(view.to_components())


class GreedCommandFixTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        await db.conn.executescript('''
            CREATE TABLE afk (guild_id INTEGER, user_id INTEGER, reason TEXT, since INTEGER, PRIMARY KEY(guild_id,user_id));
            CREATE TABLE autoreacts (guild_id INTEGER, keyword TEXT, emoji TEXT, PRIMARY KEY(guild_id,keyword));
        ''')
        await db.conn.commit()
        self.user = SimpleNamespace(id=2, mention='<@2>', bot=False,
                                    guild_permissions=SimpleNamespace(manage_guild=True))
        self.guild = SimpleNamespace(id=1)
        self.message = SimpleNamespace(add_reaction=AsyncMock())
        self.ctx = SimpleNamespace(guild=self.guild, author=self.user, message=self.message, send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_afk_toggle_button_and_persistence(self):
        bot = SimpleNamespace(get_context=AsyncMock(return_value=SimpleNamespace(command=None)))
        cog = Misc(bot)
        await Misc.afk_cmd.callback(cog, self.ctx)
        self.assertEqual((await db.fetchone('SELECT reason FROM afk WHERE guild_id=? AND user_id=?', 1, 2))[0], 'AFK')
        view = self.ctx.send.await_args.kwargs['view']
        self.assertIsInstance(view, AfkView)
        self.assertEqual(view.to_components()[0]['accent_color'], 0x93DA6F)
        await Misc.afk_cmd.callback(cog, self.ctx)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM afk'))
        self.assertIn('no longer AFK', payload(self.ctx.send.await_args.kwargs['view']))
        with patch('cogs.misc.time.time', return_value=100):
            await Misc.afk_cmd.callback(cog, self.ctx, reason='lunch')
        view = self.ctx.send.await_args.kwargs['view']
        denied = SimpleNamespace(guild_id=1, user=SimpleNamespace(id=5), response=SimpleNamespace(send_message=AsyncMock()))
        await view.clear_afk(denied)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM afk'))
        allowed = SimpleNamespace(guild_id=1, user=self.user, response=SimpleNamespace(defer=AsyncMock()),
                                  edit_original_response=AsyncMock())
        await view.clear_afk(allowed)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM afk'))
        self.assertFalse(allowed.edit_original_response.await_args.kwargs['allowed_mentions'].everyone)

    async def test_old_afk_button_cannot_clear_a_later_identical_session(self):
        cog = Misc(SimpleNamespace())
        with patch('cogs.misc.time.time', return_value=100):
            await Misc.afk_cmd.callback(cog, self.ctx, reason='lunch')
            old_view = self.ctx.send.await_args.kwargs['view']
            await Misc.afk_cmd.callback(cog, self.ctx, reason='lunch')
        interaction = SimpleNamespace(guild_id=1, user=self.user, response=SimpleNamespace(defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        await old_view.clear_afk(interaction)
        self.assertIn('no longer active', interaction.followup.send.await_args.args[0])
        self.assertEqual(await db.fetchone('SELECT reason FROM afk'), ('lunch',))

    async def test_afk_clear_acknowledges_and_reports_database_failure(self):
        cog = Misc(SimpleNamespace())
        await Misc.afk_cmd.callback(cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        interaction = SimpleNamespace(guild_id=1, user=self.user, response=SimpleNamespace(defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.misc.db.execute', AsyncMock(side_effect=sqlite3.OperationalError('busy'))):
            await view.clear_afk(interaction)
        interaction.response.defer.assert_awaited_once()
        self.assertIn('Could not clear', interaction.followup.send.await_args.args[0])
        self.assertIn((1, 2), cog.afk)

    async def test_afk_command_does_not_clear_a_new_status_during_dispatch(self):
        context = SimpleNamespace(command=SimpleNamespace(qualified_name='afk'))
        cog = Misc(SimpleNamespace(get_context=AsyncMock(return_value=context)))
        message = SimpleNamespace(guild=self.guild, author=self.user, content='!afk', mentions=[], reply=AsyncMock())
        await asyncio.gather(cog.on_message(message), Misc.afk_cmd.callback(cog, self.ctx))
        self.assertIn((1, 2), cog.afk)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM afk'))
        cog.bot.get_context.return_value = SimpleNamespace(command=None)
        message.content = 'back'
        await cog.on_message(message)
        self.assertNotIn((1, 2), cog.afk)
        message.reply.assert_awaited_once()

    async def test_autoreact_setup_add_and_clear_are_scoped_and_permission_checked(self):
        cog = Automation(SimpleNamespace())
        await Automation.autoreact.callback(cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertIn('no autoreacts', payload(view))
        self.assertIn('add', Automation.re_create.aliases)
        denied = SimpleNamespace(user=SimpleNamespace(id=2, guild_permissions=SimpleNamespace(manage_guild=False)),
                                 guild_id=1, response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        manage = AutoReactView(cog, self.ctx, 'manage')
        interaction = SimpleNamespace(response=SimpleNamespace(send_modal=AsyncMock()))
        await manage.add(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        submission = SimpleNamespace(guild_id=1, user=self.user, response=SimpleNamespace(defer=AsyncMock()),
                                     edit_original_response=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()))
        await modal._cb(submission, ['Hello', '⭐'])
        self.message.add_reaction.assert_awaited_once_with('⭐')
        self.assertEqual(await db.fetchone('SELECT keyword,emoji FROM autoreacts WHERE guild_id=?', 1), ('hello', '⭐'))
        self.assertIn('hello', payload(submission.edit_original_response.await_args.kwargs['view']))
        await db.execute('INSERT INTO autoreacts VALUES (?,?,?)', 9, 'other', '⭐')
        result = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock())
        await AutoReactView(cog, self.ctx, 'confirm').clear(result)
        self.assertEqual(await db.fetchall('SELECT guild_id FROM autoreacts'), [(9,)])
        self.assertNotIn(1, cog.reacts)

    async def test_autoreact_command_does_not_ping_mentions(self):
        cog = Automation(SimpleNamespace())
        await Automation.re_create.callback(cog, self.ctx, '@everyone', '⭐')
        self.assertFalse(self.ctx.send.await_args.kwargs['allowed_mentions'].everyone)
        self.assertEqual(await db.fetchone('SELECT keyword FROM autoreacts'), ('@everyone',))

    async def test_google_image_navigation_and_translation(self):
        external = ExternalTools()
        source = SimpleNamespace(ddg_images=AsyncMock(return_value=['http://invalid.example/a', 'https://example.com/1.png',
                                                                    'https://example.com/2.png']))
        self.ctx.bot = SimpleNamespace(get_cog=lambda _: source)
        await ExternalTools.google_image.callback(external, self.ctx, query='pig')
        view = self.ctx.send.await_args.kwargs['view']
        self.assertIsInstance(view, ImageSearchView)
        self.assertIn('Page 1 of 2', payload(view))
        buttons = [x for x in view.walk_children() if isinstance(x, ui.Button)]
        self.assertTrue(buttons[0].disabled)
        next_interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await buttons[1].callback(next_interaction)
        self.assertIn('Page 2 of 2', payload(next_interaction.response.edit_message.await_args.kwargs['view']))
        denied = SimpleNamespace(user=SimpleNamespace(id=9), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        external.get_object = AsyncMock(return_value={'responseStatus': 200, 'responseData': {'translatedText': 'maiale'}})
        await ExternalTools.google_translate.callback(external, self.ctx, 'italian', text='pig')
        self.assertEqual(external.get_object.await_args.args[1]['langpair'], 'en|it')
        self.assertIn('maiale', payload(self.ctx.send.await_args.kwargs['view']))
        self.assertIn('english to italian', payload(self.ctx.send.await_args.kwargs['view']))
        external.get_object.reset_mock()
        await ExternalTools.google_translate.callback(external, self.ctx, 'maiale', text='pig')
        external.get_object.assert_not_awaited()
        self.assertIn('not supported', payload(self.ctx.send.await_args.kwargs['view']))

    async def test_image_provider_ignores_malformed_results(self):
        cog = Misc(SimpleNamespace())
        cog.tget = AsyncMock(return_value='vqd="123-456"')
        cog.jget = AsyncMock(return_value={'results': [None, 'bad', {'image': None},
                                                       {'image': 'https://example.com/good.png'}]})
        self.assertEqual(await cog.ddg_images('pig'), ['https://example.com/good.png'])
        cog.jget.return_value = ['not an object']
        self.assertEqual(await cog.ddg_images('pig'), [])

    async def test_ticket_commands_are_registered_with_permissions(self):
        self.assertIn('tickets', Tickets.ticket.aliases)
        self.assertIn('tix', Tickets.ticket.aliases)
        for command in (Tickets.t_panel, Tickets.t_panel_setup, Tickets.t_panel_list,
                        Tickets.t_panel_manage, Tickets.t_panel_send, Tickets.t_panel_delete, Tickets.t_list):
            self.assertTrue(command.checks)
        self.assertIn('open', Tickets.t_create.aliases)
        self.assertIn('reopen', Tickets.ticket.all_commands)
        self.assertIn('delete', Tickets.ticket.all_commands)
