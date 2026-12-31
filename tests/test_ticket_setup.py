import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from cogs.ticketpanels import PanelWizard, TicketPanels, initial_panel, parse_delay, parse_id, parse_ids
from cogs.tickets import TicketSetup, Tickets, blocks_to_items
from utils import db


def interaction(user, guild, *, message=None):
    return SimpleNamespace(user=user, guild=guild, guild_id=guild.id, message=message,
                           response=SimpleNamespace(send_modal=AsyncMock(), send_message=AsyncMock(),
                                                    defer=AsyncMock(), edit_message=AsyncMock()))


def button(view, label):
    return next(item for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.label == label)


class TicketInputTests(unittest.TestCase):
    def test_delete_delay_validation(self):
        self.assertEqual(parse_delay('5m'), 300)
        self.assertEqual(parse_delay('1h'), 3600)
        for value in ('-1', '1w', '8d', '9999999s'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_delay(value)
    def test_ids_accept_mentions_and_reject_wrong_types_or_out_of_range(self):
        self.assertEqual(parse_id('<#123>', 'channel'), 123)
        self.assertEqual(parse_ids('<@&123>, 456 <@&123>'), [123, 456])
        for value, kind in (('<@123>', 'role'), ('<#123>', 'role'), ('<@&123>', 'channel'), ('0', 'channel'),
                            ('9223372036854775808', 'channel'), ('999999999999999999999999', 'role')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_id(value, kind)


class TicketSetupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        async def wait():
            await asyncio.Event().wait()
        self.guild = SimpleNamespace(id=1, name='Server', icon=None, get_channel=lambda _: None,
                                     get_role=lambda _: None, me=SimpleNamespace(guild_permissions=discord.Permissions(manage_channels=True, manage_roles=True)))
        self.author = SimpleNamespace(id=42, guild_permissions=discord.Permissions(administrator=True, manage_guild=True))
        self.ctx = SimpleNamespace(guild=self.guild, author=self.author, send=AsyncMock())
        self.bot = SimpleNamespace(wait_until_ready=wait)
        self.tickets = Tickets(self.bot)
        await self.tickets.cog_load()
        self.panels = TicketPanels(self.bot)
        await self.panels.cog_load()

    async def asyncTearDown(self):
        await self.panels.cog_unload()
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_large_imported_builder_stays_renderable(self):
        setup = TicketSetup(self.ctx, None)
        setup.blocks.extend({'type': 'text', 'content': 'a' * 1000} for _ in range(28))
        view = setup.builder()
        selects = [item for item in view.walk_children() if isinstance(item, discord.ui.Select)]
        self.assertTrue(all(len(item.options) <= 25 for item in selects))
        self.assertLessEqual(len(list(view.walk_children())), 40)
        self.assertLessEqual(sum(len(item.content) for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)), 4000)
        self.assertEqual(len(setup.blocks), 30)

    async def test_category_add_rejects_plain_text_as_emoji(self):
        await Tickets.cat_add.callback(self.tickets, self.ctx)
        i = interaction(self.author, self.guild)
        await button(self.ctx.send.await_args.kwargs['view'], 'Add Category').callback(i)
        modal = i.response.send_modal.await_args.args[0]
        await modal._cb(i, ['Support', 'not an emoji'])
        self.assertIsNone(await db.fetchone('SELECT id FROM ticket_categories WHERE guild_id=1'))
        i.response.send_message.assert_awaited()

    async def test_channel_and_role_mentions_resolve_uncached_and_update_panel(self):
        category = MagicMock(spec=discord.CategoryChannel)
        text = MagicMock(spec=discord.TextChannel)
        text.permissions_for.return_value = discord.Permissions(view_channel=True, send_messages=True, attach_files=True)
        self.guild.fetch_channel = AsyncMock(side_effect=lambda cid: {123: category, 456: text}[cid])
        role = MagicMock(spec=discord.Role)
        role.id = 789
        role.is_default.return_value = False
        self.guild.fetch_roles = AsyncMock(return_value=[role])
        wizard = PanelWizard(self.panels, self.ctx)
        wizard.message = SimpleNamespace(edit=AsyncMock())
        start = interaction(self.author, self.guild)
        await wizard.channels(start)
        modal = start.response.send_modal.await_args.args[0]
        for field, value in zip(modal.inputs, ('<#123>', '<#456>', '456')):
            field._value = value
        submit = interaction(self.author, self.guild)
        await modal.on_submit(submit)
        self.assertEqual((wizard.data['parent'], wizard.data['transcript'], wizard.data['panel_channel']), (123, 456, 456))
        self.assertEqual(self.guild.fetch_channel.await_count, 3)
        wizard.message.edit.assert_awaited_once()
        start = interaction(self.author, self.guild)
        await wizard.roles(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = '<@&789>'
        await modal.on_submit(interaction(self.author, self.guild))
        self.assertEqual(wizard.data['roles'], [789])
        self.guild.fetch_roles.assert_awaited_once()
        await wizard.save(interaction(self.author, self.guild))
        saved = await self.panels.panel(1, wizard.panel_id)
        self.assertEqual((saved['parent'], saved['transcript'], saved['panel_channel'], saved['roles']), (123, 456, 456, [789]))

    async def test_behaviour_display_and_channel_select_settings_persist(self):
        wizard = PanelWizard(self.panels, self.ctx)
        wizard.message = SimpleNamespace(edit=AsyncMock())
        start = interaction(self.author, self.guild)
        await wizard.behaviour(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.delay._value, modal.maximum._value = '5m', '3'
        if isinstance(modal.pin, discord.ui.Select):
            modal.pin._values, modal.claims._values = ['1'], ['0']
        else:
            modal.pin._value, modal.claims._value = True, False
        await modal.on_submit(interaction(self.author, self.guild))
        start = interaction(self.author, self.guild)
        await wizard.display(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.format._values, modal.mode._values = ['username'], ['dropdown']
        modal.padding._value, modal.placeholder._value = '2', 'Choose help'
        await modal.on_submit(interaction(self.author, self.guild))
        start = interaction(self.author, self.guild)
        await wizard.select_channels(start)
        modal = start.response.send_modal.await_args.args[0]
        self.assertEqual(len(modal.to_dict()['components']), 4)
        category = MagicMock(spec=discord.CategoryChannel)
        channel = MagicMock(spec=discord.TextChannel)
        channel.permissions_for.return_value = discord.Permissions(view_channel=True, send_messages=True, attach_files=True)
        self.guild.get_channel = lambda cid: {111: channel, 222: category}.get(cid)
        if hasattr(modal, 'selectors'):
            for key, select, _ in modal.selectors:
                select._values = [SimpleNamespace(id=111 if key in ('panel_channel', 'transcript') else 222)]
        else:
            for field, value in zip(modal.inputs, ('222', '111', '111', '222')):
                field._value = value
        await modal.on_submit(interaction(self.author, self.guild))
        start = interaction(self.author, self.guild)
        await wizard.messages(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = 'Welcome {user} to {category}'
        await modal.on_submit(interaction(self.author, self.guild))
        await wizard.save(interaction(self.author, self.guild))
        saved = await self.panels.panel(1, wizard.panel_id)
        self.assertEqual((saved['delete_delay'], saved['max_open'], saved['auto_pin'], saved['claims']), (300, 3, True, False))
        self.assertEqual((saved['name_format'], saved['padding'], saved['placeholder'], saved['mode']), ('username', 2, 'Choose help', 'dropdown'))
        self.assertEqual((saved['panel_channel'], saved['transcript'], saved['parent'], saved['closed_parent']), (111, 111, 222, 222))
        self.assertEqual(saved['welcome_message'], 'Welcome {user} to {category}')

    async def test_edit_imported_panel_with_emoji_only_button_and_long_description(self):
        data = initial_panel()
        data.update(label='', emoji='🔒', name='n' * 90, description='d' * 2200)
        wizard = PanelWizard(self.panels, self.ctx, data, panel_id=1)
        wizard.message = SimpleNamespace(edit=AsyncMock())
        start = interaction(self.author, self.guild)
        await wizard.details(start)
        modal = start.response.send_modal.await_args.args[0]
        for field, value in zip(modal.inputs, (data['name'], '', data['description'], '🔒', 'success')):
            field._value = value
        submit = interaction(self.author, self.guild)
        await modal.on_submit(submit)
        submit.response.send_message.assert_not_awaited()
        self.assertEqual(wizard.data['label'], '')
        rendered = self.panels.panel_view(1, wizard.data).to_components()
        self.assertIn('🔒', str(rendered))

    async def test_edit_gallery_and_link_blocks_and_keep_invalid_input(self):
        setup = TicketSetup(self.ctx, None)
        setup.message = SimpleNamespace(edit=AsyncMock())
        setup.blocks = [{'type': 'gallery', 'urls': ['https://example.com/old.png']},
                        {'type': 'links', 'items': [('Old', 'https://example.com/old')]}, {'type': 'selector'}]
        for index, value in ((0, 'https://example.com/new.png\nhttps://example.com/second.png'),
                             (1, 'Help | https://example.com/help')):
            setup.sel = index
            start = interaction(self.author, self.guild)
            await button(setup.builder(), 'Edit').callback(start)
            modal = start.response.send_modal.await_args.args[0]
            modal.inputs[0]._value = value
            await modal.on_submit(interaction(self.author, self.guild))
        self.assertEqual(setup.blocks[0]['urls'], ['https://example.com/new.png', 'https://example.com/second.png'])
        self.assertEqual(setup.blocks[1]['items'], [('Help', 'https://example.com/help')])
        self.assertEqual(setup.message.edit.await_count, 2)
        setup.sel = 1
        start = interaction(self.author, self.guild)
        await button(setup.builder(), 'Edit').callback(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = 'Broken | javascript:alert(1)'
        rejected = interaction(self.author, self.guild)
        await modal.on_submit(rejected)
        self.assertEqual(setup.blocks[1]['items'], [('Help', 'https://example.com/help')])
        rejected.response.send_message.assert_awaited_once()

    async def test_setup_rechecks_permissions_when_modal_is_submitted(self):
        setup = TicketSetup(self.ctx, None)
        setup.blocks = [{'type': 'text', 'content': 'before'}, {'type': 'selector'}]
        start = interaction(self.author, self.guild)
        await button(setup.builder(), 'Edit').callback(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = 'after'
        self.author.guild_permissions = discord.Permissions.none()
        denied = interaction(self.author, self.guild)
        await modal.on_submit(denied)
        self.assertEqual(setup.blocks[0]['content'], 'before')
        denied.response.send_message.assert_awaited_once()

    async def test_edit_separator_and_ticket_selector(self):
        setup = TicketSetup(self.ctx, None)
        setup.message = SimpleNamespace(edit=AsyncMock())
        setup.blocks = [{'type': 'sep'}, {'type': 'selector'}]
        for index, values in ((0, ('no', 'large')), (1, ('select',))):
            setup.sel = index
            start = interaction(self.author, self.guild)
            await button(setup.builder(), 'Edit').callback(start)
            modal = start.response.send_modal.await_args.args[0]
            for field, value in zip(modal.inputs, values):
                field._value = value
            await modal.on_submit(interaction(self.author, self.guild))
        separator = blocks_to_items(setup.blocks)[0]
        self.assertFalse(separator.visible)
        self.assertEqual(separator.spacing, discord.SeparatorSpacing.large)
        self.assertEqual(setup.kind, 'select')
        setup.style, setup.panel_channel = 'container', 456
        await setup.save(interaction(self.author, self.guild))
        stored = await db.fetchone('SELECT panel_type,panel_data FROM ticket_config WHERE guild_id=?', 1)
        self.assertEqual(stored[0], 'select')
        self.assertEqual(json.loads(stored[1])['blocks'][0], {'type': 'sep', 'visible': False, 'spacing': 'large'})

    async def test_embed_setup_can_select_ticket_opener_style(self):
        setup = TicketSetup(self.ctx, None)
        setup.style = 'embed'
        view = setup.configure()
        selector = next(item for item in view.walk_children()
                        if isinstance(item, discord.ui.Select) and item.placeholder == 'Ticket opener style...')
        selector._values = ['select']
        response = interaction(self.author, self.guild)
        await selector.callback(response)
        self.assertEqual(setup.kind, 'select')
        response.response.edit_message.assert_awaited_once()

    async def test_ticket_form_uses_category_id_and_saves_questions_in_own_guild(self):
        first = await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)',
                                1, 'Support', None, json.dumps(['Old']))
        await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)',
                        2, 'Support', None, json.dumps(['Other guild']))
        message = SimpleNamespace(edit=AsyncMock())
        self.ctx.send.return_value = message
        await Tickets.t_form.callback(self.tickets, self.ctx, category=str(first))
        start = interaction(self.author, self.guild)
        await button(self.ctx.send.await_args.kwargs['view'], 'Edit Questions').callback(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value, modal.inputs[1]._value = 'Describe the issue', 'Order number*'
        await modal.on_submit(interaction(self.author, self.guild))
        row = await db.fetchone('SELECT questions FROM ticket_categories WHERE id=? AND guild_id=?', first, 1)
        self.assertEqual(json.loads(row[0]), ['Describe the issue', 'Order number*'])
        self.assertEqual(json.loads((await db.fetchone('SELECT questions FROM ticket_categories WHERE guild_id=?', 2))[0]), ['Other guild'])
        message.edit.assert_awaited_once()
        opening = interaction(self.author, self.guild)
        opening.type = discord.InteractionType.component
        opening.data = {'custom_id': f'tkt:open:{first}'}
        await self.tickets.on_interaction(opening)
        questions = opening.response.send_modal.await_args.args[0].inputs
        self.assertEqual([field.label for field in questions], ['Describe the issue', 'Order number'])
        self.assertTrue(all(field.required for field in questions))

    async def test_ticket_form_rejects_unauthorized_and_long_questions(self):
        ident = await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)',
                                1, 'Support', None, json.dumps(['Old']))
        self.ctx.send.return_value = SimpleNamespace(edit=AsyncMock())
        await Tickets.t_form.callback(self.tickets, self.ctx, category=str(ident))
        start = interaction(self.author, self.guild)
        await button(self.ctx.send.await_args.kwargs['view'], 'Edit Questions').callback(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = 'x' * 46
        invalid = interaction(self.author, self.guild)
        await modal.on_submit(invalid)
        invalid.response.send_message.assert_awaited_once()
        modal.inputs[0]._value = 'New question'
        outsider = SimpleNamespace(id=43, guild_permissions=discord.Permissions(manage_guild=True))
        denied = interaction(outsider, self.guild)
        await modal.on_submit(denied)
        denied.response.send_message.assert_awaited_once()
        self.assertEqual(json.loads((await db.fetchone('SELECT questions FROM ticket_categories WHERE id=?', ident))[0]), ['Old'])

    async def test_category_creation_and_questions_update_original_after_modal_submit(self):
        original = SimpleNamespace(edit=AsyncMock())
        self.ctx.send.return_value = original
        await Tickets.cat_add.callback(self.tickets, self.ctx)
        start = interaction(self.author, self.guild)
        await button(self.ctx.send.await_args.kwargs['view'], 'Add Category').callback(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = 'Orders'
        modal.inputs[1]._value = ''
        await modal.on_submit(interaction(self.author, self.guild))
        added = original.edit.await_args.kwargs['view']
        start = interaction(self.author, self.guild)
        await button(added, 'Add Questions').callback(start)
        modal = start.response.send_modal.await_args.args[0]
        modal.inputs[0]._value = 'Order number'
        await modal.on_submit(interaction(self.author, self.guild))
        self.assertEqual(json.loads((await db.fetchone('SELECT questions FROM ticket_categories WHERE guild_id=?', 1))[0]), ['Order number'])
        self.assertEqual(original.edit.await_count, 2)

    async def test_category_list_and_remove_use_real_id_and_guild(self):
        own = await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)', 1, 'Orders', None, '[]')
        foreign = await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)', 2, 'Other', None, '[]')
        await Tickets.cat_list.callback(self.tickets, self.ctx)
        self.assertIn(f'`{own}`', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await Tickets.cat_remove.callback(self.tickets, self.ctx, name=str(foreign))
        self.assertIsNotNone(await db.fetchone('SELECT id FROM ticket_categories WHERE id=?', foreign))
        await Tickets.cat_remove.callback(self.tickets, self.ctx, name=str(own))
        self.assertIsNone(await db.fetchone('SELECT id FROM ticket_categories WHERE id=?', own))

    async def test_category_remove_preserves_numeric_names_and_supports_explicit_id(self):
        ident = await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)', 1, 'Orders', None, '[]')
        numeric_name = await db.insert('INSERT INTO ticket_categories (guild_id,name,emoji,questions) VALUES (?,?,?,?)', 1, str(ident), None, '[]')
        await Tickets.cat_remove.callback(self.tickets, self.ctx, name=str(ident))
        self.assertIsNone(await db.fetchone('SELECT id FROM ticket_categories WHERE id=?', numeric_name))
        self.assertIsNotNone(await db.fetchone('SELECT id FROM ticket_categories WHERE id=?', ident))
        await Tickets.cat_remove.callback(self.tickets, self.ctx, name=f'id:{ident}')
        self.assertIsNone(await db.fetchone('SELECT id FROM ticket_categories WHERE id=?', ident))
