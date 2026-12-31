import asyncio
import datetime
import io
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from contextlib import asynccontextmanager

import discord
from discord.ext import commands
from discord.ext.commands.view import StringView
from cogs.ticketpanels import PanelWizard, TicketPanels, initial_panel, category_version
from cogs.tickets import Tickets, is_support
from cogs.ownerextras import OwnerExtras
from utils import db
from utils.ticketclose import ClosedTicket
from utils.ticketlocks import next_ticket_number, ticket_open_lock


class Member:
    def __init__(self, ident, guild=None):
        self.id, self.guild, self.bot = ident, guild, False
        self.mention = f'<@{ident}>'
        self.guild_permissions = SimpleNamespace(manage_guild=False, manage_channels=False, administrator=False)
        self.roles = []
    def __hash__(self):
        return hash(self.id)


class TicketPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        async def wait():
            await asyncio.Event().wait()
        self.channels = {}
        self.guild = SimpleNamespace(id=1, name='Server', icon=None, default_role=object(), me=Member(99),
                                     get_role=lambda _: None, get_channel=lambda cid: self.channels.get(cid),
                                     get_member=lambda uid: self.owner if uid == 2 else None)
        self.owner = Member(2, self.guild)
        self.owner.send = AsyncMock()
        self.guild.me.guild_permissions = SimpleNamespace(manage_channels=True, manage_roles=True, manage_guild=False)
        self.bot = SimpleNamespace(wait_until_ready=wait, get_guild=lambda _: self.guild, get_cog=lambda _: None)
        self.tickets = Tickets(self.bot)
        await self.tickets.cog_load()
        self.cog = TicketPanels(self.bot)
        await self.cog.cog_load()
        self.cog.recovery_ready = True
        await db.execute('INSERT INTO ticket_config (guild_id,panel_style,panel_data,panel_type,counter) VALUES (?,?,?,?,?)', 1, 'embed', '{}', 'button', 5)
        await db.execute('INSERT INTO ticket_panels (id,guild_id,data) VALUES (?,?,?)', 1, 1, json.dumps(initial_panel()))
        self.channel = SimpleNamespace(id=200, guild=self.guild, mention='<#200>', send=AsyncMock(), delete=AsyncMock(), edit=AsyncMock(),
                                       set_permissions=AsyncMock(), permissions_for=lambda _: SimpleNamespace(manage_channels=False),
                                       overwrites_for=lambda _: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True))
        self.channels[200] = self.channel
        async def create(*args, **kwargs):
            return self.channel
        self.guild.create_text_channel = AsyncMock(side_effect=create)

    async def asyncTearDown(self):
        await self.cog.cog_unload()
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def add_open_ticket(self, transcript_id=None, opened=None):
        opened = opened or int(time.time()) - 2000
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number,category_id) VALUES (?,?,?,?,NULL)', 200, 1, 2, 6)
        await db.execute('INSERT INTO ticket_panel_tickets (channel_id,guild_id,owner_id,panel_id,number,category_name,support_roles,transcript_id,opened,last_activity) VALUES (?,?,?,?,?,?,?,?,?,?)',
                         200, 1, 2, 1, 6, 'Support', '[]', transcript_id, opened, opened)
        self.cog.known_channels.add(200)
        self.cog.active_channels.add(200)

    async def add_imported_panel(self, panel_id=-4200000000000000000, guild_id=1):
        data = initial_panel()
        data.update(name='Imported', legacy_index=0)
        await db.execute('INSERT INTO ticket_panels (id,guild_id,data) VALUES (?,?,?)', panel_id, guild_id, json.dumps(data))
        return data

    async def test_unsigned_imported_panel_id_sends_with_the_original_button_id(self):
        panel_id = -4200000000000000000
        await self.add_imported_panel(panel_id)
        self.channel.permissions_for = lambda _: SimpleNamespace(view_channel=True, send_messages=True)
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, send=AsyncMock())
        await TicketPanels.send_panel.callback(self.cog, ctx, -panel_id)
        view = self.channel.send.await_args.kwargs['view']
        self.assertIn(f'tp:open:{panel_id}:0', str(view.to_components()))
        self.assertIsNone(await db.fetchone('SELECT id FROM ticket_panels WHERE id=?', -panel_id))
        interaction = SimpleNamespace(type=discord.InteractionType.component, guild=self.guild, guild_id=1,
                                      data={'custom_id': f'tp:open:{panel_id}:0'},
                                      response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        with patch.object(self.cog, 'open_ticket', AsyncMock()) as opened:
            await self.cog.on_interaction(interaction)
        opened.assert_awaited_once_with(interaction, panel_id, 0, expected_version=category_version(initial_panel()))

    async def test_unsigned_imported_id_manages_and_deletes_the_stored_panel(self):
        panel_id = -4200000000000000000
        await self.add_imported_panel(panel_id)
        self.owner.guild_permissions.administrator = True
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, send=AsyncMock())
        await TicketPanels.manage.callback(self.cog, ctx, -panel_id)
        wizard = ctx.send.await_args.kwargs['view']
        self.assertIsInstance(wizard, PanelWizard)
        self.assertEqual(wizard.panel_id, panel_id)
        wizard.data['name'] = 'Updated'
        saved = SimpleNamespace(user=self.owner, guild=self.guild, guild_id=1,
                                response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
        await wizard.save(saved)
        self.assertEqual((await self.cog.panel(1, panel_id))['name'], 'Updated')
        self.assertIn(str(-panel_id), str(saved.response.edit_message.await_args.kwargs['view'].to_components()))
        await TicketPanels.delete_panel.callback(self.cog, ctx, -panel_id)
        view = ctx.send.await_args.kwargs['view']
        confirm = next(item for item in view.children if getattr(item, 'label', None) == 'Delete Panel')
        interaction = SimpleNamespace(user=self.owner, response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
        await confirm.callback(interaction)
        self.assertIsNone(await self.cog.panel(1, panel_id))

    async def test_unsigned_alias_is_guild_scoped_and_does_not_shadow_real_positive_id(self):
        panel_id = -4200000000000000000
        await self.add_imported_panel(panel_id, guild_id=2)
        self.assertIsNone(await self.cog.resolve_panel(1, -panel_id))
        await self.add_imported_panel(panel_id - 1, guild_id=1)
        self.assertIsNone(await self.cog.resolve_panel(1, 2**63))
        legacy_id = panel_id - 1
        data = initial_panel()
        data['name'] = 'Existing positive ID'
        await db.execute('INSERT INTO ticket_panels (id,guild_id,data) VALUES (?,?,?)', -legacy_id, 1, json.dumps(data))
        resolved = await self.cog.resolve_panel(1, -legacy_id)
        self.assertEqual((resolved[0], resolved[1]['name']), (-legacy_id, 'Existing positive ID'))
        ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        await self.cog.show_panels(ctx)
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn(f'`{legacy_id}`', output)
        self.assertIn(f'`{-legacy_id}`', output)

    async def test_list_shows_unsigned_imported_id_without_collision(self):
        panel_id = -4200000000000000000
        await self.add_imported_panel(panel_id)
        ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        await self.cog.show_panels(ctx)
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn(f'`{-panel_id}`', output)
        self.assertNotIn(f'`{panel_id}`', output)

    async def test_send_accepts_announcement_channel_mention(self):
        panel_id = -4200000000000000000
        await self.add_imported_panel(panel_id)
        channel_id = 123456789012345678
        channel = MagicMock(spec=discord.TextChannel)
        channel.id, channel.type, channel.mention = channel_id, discord.ChannelType.news, f'<#{channel_id}>'
        channel.permissions_for.return_value = SimpleNamespace(view_channel=True, send_messages=True)
        channel.send = AsyncMock()
        self.channels[channel_id] = channel
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, bot=self.bot, send=AsyncMock())
        converted = await commands.TextChannelConverter().convert(ctx, f'<#{channel_id}>')
        await TicketPanels.send_panel.callback(self.cog, ctx, -panel_id, converted)
        channel.send.assert_awaited_once()
        self.assertIn(f'tp:open:{panel_id}:0', str(channel.send.await_args.kwargs['view'].to_components()))

    async def test_ticket_panel_send_parses_announcement_mention_and_renders_imported_panel(self):
        panel_id = -4200000000000000000
        data = await self.add_imported_panel(panel_id)
        channel_id = 1544463419640385556
        channel = MagicMock(spec=discord.TextChannel)
        channel.id, channel.type, channel.mention = channel_id, discord.ChannelType.news, f'<#{channel_id}>'
        channel.permissions_for.return_value = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
        channel.send = AsyncMock()
        self.channels[channel_id] = channel
        self.bot.get_command = lambda name: TicketPanels.send_panel if name == 'ticketpanel send' else None
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, bot=self.bot,
                              message=SimpleNamespace(attachments=[]), view=StringView(f'{-panel_id} <#{channel_id}>'), send=AsyncMock())
        async def invoke(command, *args):
            await command.callback(self.cog, ctx, *args)
        ctx.invoke = invoke
        await Tickets.t_panel_send._parse_arguments(ctx)
        await Tickets.t_panel_send.callback(self.tickets, *ctx.args)
        sent = channel.send.await_args.kwargs
        self.assertNotIn('embed', sent)
        card = sent['view'].to_components()[0]
        self.assertIsNone(card['accent_color'])
        self.assertIn(data['name'], card['components'][0]['content'])
        self.assertIn(data['description'], card['components'][0]['content'])
        controls = sent['view'].to_components()[1]
        self.assertEqual(controls['components'][0]['custom_id'], f'tp:open:{panel_id}:0')

    async def test_panel_controls_are_below_the_neutral_container(self):
        for mode in ('buttons', 'dropdown'):
            data = initial_panel()
            data.update(mode=mode, categories=[{'name': 'Help', 'emoji': ''}])
            components = self.cog.panel_view(1, data).to_components()
            self.assertEqual([part['type'] for part in components], [17, 1])
            self.assertIsNone(components[0]['accent_color'])
            self.assertEqual([part['type'] for part in components[0]['components']], [10])
            self.assertEqual(components[1]['components'][0]['type'], 2 if mode == 'buttons' else 3)

    async def test_old_category_button_is_rejected_after_reordering(self):
        data = initial_panel()
        data['categories'] = [{'name': 'Help', 'emoji': ''}, {'name': 'Sales', 'emoji': ''}]
        custom_id = self.cog.panel_view(1, data).to_components()[1]['components'][0]['custom_id']
        data['categories'].reverse()
        await db.execute('UPDATE ticket_panels SET data=? WHERE id=?', json.dumps(data), 1)
        interaction = SimpleNamespace(type=discord.InteractionType.component, guild=self.guild,
                                      data={'custom_id': custom_id},
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        with patch.object(self.cog, 'open_ticket', AsyncMock()) as opened:
            await self.cog.on_interaction(interaction)
        opened.assert_not_awaited()
        self.assertIn('panel changed', interaction.response.send_message.await_args.args[0])

    async def test_imported_panel_does_not_need_embed_permission(self):
        panel_id = -4200000000000000000
        await self.add_imported_panel(panel_id)
        self.channel.permissions_for = lambda _: SimpleNamespace(view_channel=True, send_messages=True, embed_links=False)
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, send=AsyncMock())
        await TicketPanels.send_panel.callback(self.cog, ctx, -panel_id)
        sent = self.channel.send.await_args.kwargs
        self.assertNotIn('embed', sent)
        card = sent['view'].to_components()[0]
        self.assertIsNone(card['accent_color'])
        self.assertEqual([part['type'] for part in card['components']], [10])
        self.assertEqual(sent['view'].to_components()[1]['type'], 1)

    async def test_panel_display_dropdown_and_custom_open_limit(self):
        data = initial_panel()
        data.update(mode='dropdown', placeholder='Select support', categories=[{'name': 'Help', 'emoji': ''}], max_open=2,
                    name_format='username', claims=False, auto_pin=True, welcome_message='Welcome {user} to {category}')
        await db.execute('UPDATE ticket_panels SET data=? WHERE id=?', json.dumps(data), 1)
        self.assertIn('Select support', str(self.cog.panel_view(1, data).to_components()))
        self.owner.name = 'Example User'
        sent = SimpleNamespace(pin=AsyncMock())
        self.channel.send.return_value = sent
        self.channels[201] = SimpleNamespace(id=201)
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number) VALUES (?,?,?,?)', 201, 1, 2, 5)
        interaction = SimpleNamespace(guild=self.guild, user=self.owner, followup=SimpleNamespace(send=AsyncMock()))
        await self.cog.open_ticket(interaction, 1, 0)
        self.assertEqual(self.guild.create_text_channel.await_args.args[0], 'ticket-example-user')
        sent.pin.assert_awaited_once()
        self.assertNotIn('tkt:claim', str(self.channel.send.await_args.kwargs['view'].to_components()))
        self.assertIn('Welcome <@2> to Help', str(self.channel.send.await_args.kwargs['view'].to_components()))
        await self.cog.open_ticket(interaction, 1, 0)
        self.assertEqual(self.guild.create_text_channel.await_count, 1)
        self.assertIn('limit reached', interaction.followup.send.await_args.args[0])

    async def test_delayed_delete_is_archived_and_survives_a_retry(self):
        await self.add_open_ticket(transcript_id=201)
        data = initial_panel()
        data.update(delete_delay=300, claims=False)
        await db.execute('UPDATE ticket_panels SET data=?,deleted=1 WHERE id=?', json.dumps(data), 1)
        log = SimpleNamespace(id=201, send=AsyncMock())
        self.channels[201] = log
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(return_value=io.BytesIO(b'test'))), patch('cogs.ticketpanels.time.time', return_value=1000):
            await self.cog.close(self.channel, self.owner)
            self.assertEqual(await self.cog.delete_ticket(self.channel, self.owner), 300)
        self.assertEqual(sum('file' in call.kwargs for call in log.send.await_args_list), 1)
        self.channel.delete.assert_not_awaited()
        self.assertEqual(await db.fetchone('SELECT due FROM ticket_pending_deletions WHERE channel_id=?', 200), (1300,))
        self.assertEqual((await self.cog.ticket(200))[10], 1)
        with self.assertRaisesRegex(ValueError, 'pending deletion'):
            await self.cog.reopen(self.channel)
        await self.cog.process_pending_deletions(1299)
        self.channel.delete.assert_not_awaited()
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(return_value=io.BytesIO(b'latest'))) as build:
            await self.cog.process_pending_deletions(1300)
        build.assert_awaited_once()
        self.channel.delete.assert_awaited_once()
        self.assertIsNone(await self.cog.ticket(200))
        self.assertIsNone(await db.fetchone('SELECT 1 FROM ticket_pending_deletions WHERE channel_id=?', 200))

    async def test_ticket_log_and_history_are_limited_to_support(self):
        await self.add_open_ticket(transcript_id=201)
        log = SimpleNamespace(id=201, send=AsyncMock())
        self.channels[201] = log
        row = await self.cog.ticket(200)
        await self.cog.log_event(self.channel, row, 'Opened', self.owner)
        components = log.send.await_args.kwargs['view'].to_components()
        self.assertEqual([component['type'] for component in components], [17, 1, 1])
        self.assertEqual(components[1]['components'][0]['label'], 'Go to ticket')
        self.assertEqual(components[2]['components'][0]['label'], 'History')
        self.assertEqual(components[2]['components'][0]['custom_id'], 'tp:history:200')
        history = SimpleNamespace(type=discord.InteractionType.component, guild=self.guild,
                                  data={'custom_id': 'tp:history:200'}, user=self.owner,
                                  response=SimpleNamespace(send_message=AsyncMock()))
        await self.cog.on_interaction(history)
        self.assertEqual(history.response.send_message.await_args.args[0], 'Ticket history is unavailable.')
        self.owner.guild_permissions.manage_guild = True
        await self.cog.on_interaction(history)
        self.assertIn('Opened', str(history.response.send_message.await_args.kwargs['view'].to_components()))

    async def test_ticket_reopen_requires_staff_and_uses_advanced_restore(self):
        await self.add_open_ticket()
        await db.execute('UPDATE tickets SET open=0 WHERE channel_id=?', 200)
        await db.execute('UPDATE ticket_panel_tickets SET closed=1 WHERE channel_id=?', 200)
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, send=AsyncMock())
        await Tickets.t_reopen.callback(self.tickets, ctx)
        self.assertIn('Only support staff', str(ctx.send.await_args.kwargs['view'].to_components()))
        staff = Member(7, self.guild)
        staff.guild_permissions.manage_guild = True
        ctx.author = staff
        await Tickets.t_reopen.callback(self.tickets, ctx)
        self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=?', 200), (1,))
        self.assertEqual(await db.fetchone('SELECT closed FROM ticket_panel_tickets WHERE channel_id=?', 200), (0,))
        self.assertIn('reopened', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_ticket_delete_requires_staff_confirmation(self):
        await self.add_open_ticket()
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        staff = Member(7, self.guild)
        staff.guild_permissions.manage_guild = True
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=staff, send=AsyncMock())
        await Tickets.t_delete.callback(self.tickets, ctx)
        self.assertIn('Close the ticket', str(ctx.send.await_args.kwargs['view'].to_components()))
        await self.cog.close(self.channel, staff)
        await Tickets.t_delete.callback(self.tickets, ctx)
        view = ctx.send.await_args.kwargs['view']
        button = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.label == 'Confirm Delete')
        denied = SimpleNamespace(user=self.owner, response=SimpleNamespace(send_message=AsyncMock()))
        with patch.object(self.cog, 'delete_ticket', new=AsyncMock()) as delete:
            await button.callback(denied)
            delete.assert_not_awaited()
            confirmation = SimpleNamespace(user=staff, guild_id=1, channel_id=200, channel=self.channel,
                                           response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
            await button.callback(confirmation)
            delete.assert_awaited_once_with(self.channel, staff)

    async def test_no_claim_commands_or_controls_for_either_ticket_kind(self):
        names = {command.name for command in Tickets.ticket.commands}
        self.assertFalse(names & {'claim', 'unclaim', 'transfer'})
        self.assertNotIn('tkt:claim', str(self.cog.controls().to_components()))
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number) VALUES (200,1,2,6)')
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, send=AsyncMock())
        await Tickets.t_controls.callback(self.tickets, ctx)
        self.assertNotIn('tkt:claim', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_left_owner_does_not_block_staff_closure_in_either_ticket_kind(self):
        staff = Member(7, self.guild)
        staff.guild_permissions.manage_guild = True
        self.guild.get_member = lambda _: None
        not_found = discord.NotFound(SimpleNamespace(status=404, reason='Not Found'),
                                     {'code': 10007, 'message': 'Unknown Member'})
        self.channel._state = SimpleNamespace(http=SimpleNamespace(
            edit_channel_permissions=AsyncMock(side_effect=not_found), delete_channel_permissions=AsyncMock()))
        self.channel.overwrites_for = lambda _: discord.PermissionOverwrite()
        await self.add_open_ticket()
        advanced = self.close_interaction()
        advanced.user = staff
        with patch.object(self.cog, 'transcript', AsyncMock()) as archive:
            await self.cog.on_interaction(advanced)
        self.assertTrue((await self.cog.ticket(200))[10])
        archive.assert_awaited_once_with(self.channel)

        await db.execute('DELETE FROM ticket_panel_tickets WHERE channel_id=200')
        await db.execute('UPDATE tickets SET open=1 WHERE channel_id=200')
        basic = self.close_interaction('tkt:close')
        basic.user = staff
        with patch.object(self.tickets, 'send_transcript', AsyncMock()) as archive:
            await self.tickets.on_interaction(basic)
        self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (0,))
        archive.assert_awaited_once_with(self.channel)
        self.channel.delete.assert_not_awaited()

    async def test_old_claim_button_does_not_change_ticket_or_permissions(self):
        await self.add_open_ticket()
        await db.execute('UPDATE tickets SET claimed_by=? WHERE channel_id=?', 7, 200)
        interaction = self.close_interaction('tkt:claim')
        await self.tickets.on_interaction(interaction)
        interaction.response.send_message.assert_awaited_once_with('Ticket claiming has been removed.', ephemeral=True)
        self.assertEqual(await db.fetchone('SELECT claimed_by,open FROM tickets WHERE channel_id=200'), (7, 1))
        self.channel.set_permissions.assert_not_awaited()

    async def test_old_bot_claim_button_is_removed_without_removing_close(self):
        self.bot.user = self.guild.me
        view = discord.ui.LayoutView(timeout=None)
        row = discord.ui.ActionRow()
        row.add_item(discord.ui.Button(label='Close', custom_id='tkt:close'))
        row.add_item(discord.ui.Button(label='Claim', custom_id='tkt:claim'))
        view.add_item(discord.ui.Container(discord.ui.TextDisplay('Ticket controls'), row))
        interaction = self.close_interaction('tkt:claim')
        interaction.message = SimpleNamespace(author=self.bot.user, channel=self.channel, webhook_id=None,
                                               flags=discord.MessageFlags(components_v2=True))
        interaction.response.edit_message = AsyncMock()
        with patch.object(discord.ui.LayoutView, 'from_message', return_value=view):
            await self.tickets.on_interaction(interaction)
        payload = str(interaction.response.edit_message.await_args.kwargs['view'].to_components())
        self.assertNotIn('tkt:claim', payload)
        self.assertIn('tkt:close', payload)
        self.assertIn('Ticket controls', payload)
        interaction.followup.send.assert_awaited_once_with('Ticket claiming has been removed.', ephemeral=True)

    async def test_ticket_move_keeps_overwrites_and_stats_use_recorded_rows(self):
        await self.add_open_ticket()
        staff = Member(7, self.guild)
        staff.guild_permissions.manage_guild = True
        category = SimpleNamespace(guild=self.guild, name='Support', permissions_for=lambda _: SimpleNamespace(view_channel=True))
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=staff, send=AsyncMock())
        await Tickets.t_move.callback(self.tickets, ctx, category=category)
        self.channel.edit.assert_awaited_once()
        self.assertFalse(self.channel.edit.await_args.kwargs['sync_permissions'])
        await Tickets.t_stats.callback(self.tickets, ctx)
        text = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Open:** 1', text)
        self.assertIn('Closed:** 0', text)

    async def test_concurrent_openers_create_only_one_ticket_and_share_number(self):
        i1 = SimpleNamespace(guild=self.guild, user=self.owner, followup=SimpleNamespace(send=AsyncMock()))
        i2 = SimpleNamespace(guild=self.guild, user=self.owner, followup=SimpleNamespace(send=AsyncMock()))
        await asyncio.gather(self.cog.open_ticket(i1, 1, 0), self.cog.open_ticket(i2, 1, 0))
        self.guild.create_text_channel.assert_awaited_once()
        self.assertEqual((await db.fetchone('SELECT number FROM tickets WHERE channel_id=?', 200))[0], 6)
        results = str(i1.followup.send.await_args) + str(i2.followup.send.await_args)
        self.assertIn('already have an open ticket', results)
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_config WHERE guild_id=?', 1))[0], 6)

    async def test_concurrent_numbers_are_unique_across_systems(self):
        values = await asyncio.gather(*(next_ticket_number(self.bot, 1) for _ in range(5)))
        self.assertEqual(sorted(values), [6, 7, 8, 9, 10])

    async def test_independent_bots_allocate_distinct_numbers(self):
        bots = [SimpleNamespace() for _ in range(5)]
        values = await asyncio.gather(*(next_ticket_number(bot, 1) for bot in bots))
        self.assertEqual(sorted(values), [6, 7, 8, 9, 10])
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_config WHERE guild_id=?', 1))[0], 10)
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', 1))[0], 10)

    async def test_ticket_open_lock_serializes_independent_bot_instances(self):
        entered, release, second_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def first():
            async with ticket_open_lock(SimpleNamespace(), 1, 2):
                entered.set()
                await release.wait()
        async def second():
            await entered.wait()
            async with ticket_open_lock(SimpleNamespace(), 1, 2):
                second_entered.set()
        a, b = asyncio.create_task(first()), asyncio.create_task(second())
        await entered.wait()
        await asyncio.sleep(0.1)
        self.assertFalse(second_entered.is_set())
        release.set()
        await asyncio.gather(a, b)
        self.assertTrue(second_entered.is_set())

    async def test_uncached_ticket_is_counted_when_fetch_is_unavailable(self):
        await self.add_open_ticket()
        self.channels.clear()
        self.assertEqual(await self.cog.open_tickets(self.guild, 2), [200])
        self.assertEqual((await db.fetchone('SELECT open FROM tickets WHERE channel_id=?', 200))[0], 1)

    async def test_confirmed_missing_ticket_is_closed_without_removing_history(self):
        await self.add_open_ticket()
        self.channels.clear()
        response = SimpleNamespace(status=404, reason='Not Found')
        self.guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(response, 'Unknown Channel'))
        self.assertEqual(await self.cog.open_tickets(self.guild, 2), [])
        self.assertEqual((await db.fetchone('SELECT open FROM tickets WHERE channel_id=?', 200))[0], 0)
        self.assertEqual((await db.fetchone('SELECT closed FROM ticket_panel_tickets WHERE channel_id=?', 200))[0], 1)

    async def test_basic_owner_cannot_remove_bot(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number,category_id) VALUES (?,?,?,?,?)', 200, 1, 2, 6, 1)
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, channel=self.channel, send=AsyncMock())
        await Tickets.t_removeuser.callback(self.tickets, ctx, self.guild.me)
        self.channel.set_permissions.assert_not_awaited()
        self.assertIn('other than the ticket owner or bot', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_owner_can_set_shared_counter(self):
        ctx = SimpleNamespace(guild=self.guild, send=AsyncMock())
        owner_cog = OwnerExtras(self.bot)
        self.assertTrue(OwnerExtras.database.checks)
        await OwnerExtras.database_tickets.callback(owner_cog, ctx, 40)
        self.assertEqual(await next_ticket_number(self.bot, 1), 41)
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_config WHERE guild_id=?', 1))[0], 41)
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', 1))[0], 41)
        await OwnerExtras.database_tickets.callback(owner_cog, ctx, -1)
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', 1))[0], 41)

    async def test_basic_reset_preserves_historical_ticket_number(self):
        await db.execute('DELETE FROM ticket_panels WHERE guild_id=1')
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number,open) VALUES (200,1,2,42,0)')
        self.owner.guild_permissions.manage_guild = True
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, send=AsyncMock())
        await Tickets.t_reset.callback(self.tickets, ctx)
        button = next(item for item in ctx.send.await_args.kwargs['view'].walk_children()
                      if getattr(item, 'label', None) == 'Confirm Reset')
        await button.callback(SimpleNamespace(user=self.owner, guild_id=1, response=SimpleNamespace(defer=AsyncMock()),
            message=SimpleNamespace(delete=AsyncMock()), channel=SimpleNamespace(send=AsyncMock())))
        self.assertEqual(await next_ticket_number(self.bot, 1), 43)

    async def test_basic_ticket_preserves_long_answers_in_an_attachment(self):
        cat = await db.insert("INSERT INTO ticket_categories (guild_id,name) VALUES (1,'Support')")
        interaction = self.close_interaction()
        answers = [(str(i), str(i) * 999 + '!') for i in range(5)]
        captured = []
        async def send(**kwargs):
            text = ''.join(getattr(item, 'content', '') for item in kwargs['view'].walk_children())
            self.assertLessEqual(len(text), 4000)
            captured.append(kwargs['file'].fp.read().decode())
        self.channel.send.side_effect = send
        await self.tickets._open_ticket(interaction, cat, answers)
        for _, answer in answers:
            self.assertIn(answer, captured[0])

    async def test_basic_ticket_rolls_back_if_posting_controls_fails(self):
        cat = await db.insert("INSERT INTO ticket_categories (guild_id,name) VALUES (1,'Support')")
        self.channel.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        with self.assertRaises(discord.HTTPException):
            await self.tickets._open_ticket(self.close_interaction(), cat)
        self.channel.delete.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM tickets WHERE channel_id=200'))

    async def test_ticket_member_http_errors_are_reported(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number) VALUES (200,1,2,6)')
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, channel=self.channel, send=AsyncMock())
        self.channel.set_permissions.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        for command in (Tickets.t_adduser, Tickets.t_removeuser):
            await command.callback(self.tickets, ctx, Member(3, self.guild))
        self.assertEqual(ctx.send.await_count, 2)

    async def test_staff_can_confirm_basic_delete_even_when_reply_channel_disappears(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number,open) VALUES (200,1,2,6,0)')
        self.owner.guild_permissions.manage_guild = True
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, channel=self.channel, send=AsyncMock())
        await Tickets.t_delete.callback(self.tickets, ctx)
        view = ctx.send.await_args.kwargs['view']
        yes = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Delete')
        self.channel.delete.assert_not_awaited()
        i = self.close_interaction()
        i.followup.send.side_effect = discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'channel removed')
        with patch.object(self.tickets, 'send_transcript', AsyncMock(return_value=True)) as archive:
            await yes.callback(i)
        archive.assert_awaited_once()
        self.channel.delete.assert_awaited_once()

    async def test_gateway_session_rechecks_activity(self):
        self.cog.recover_activity = AsyncMock()
        await self.cog.on_ready()
        self.cog.recover_activity.assert_awaited_once()

    async def test_inactivity_loop_continues_after_one_bad_ticket(self):
        await self.add_open_ticket()
        await db.execute("INSERT INTO ticket_panel_tickets SELECT 201,guild_id,owner_id,panel_id,number,category_name,support_roles,transcript_id,opened,last_activity,creator_sent,closed,retry_after,activity_known,archived FROM ticket_panel_tickets WHERE channel_id=200")
        self.channels[201] = SimpleNamespace(id=201)
        real = self.cog.ticket
        async def lookup(channel_id):
            if channel_id == 200:
                raise RuntimeError('database busy')
            return await real(channel_id)
        with patch.object(self.cog, 'ticket', side_effect=lookup), patch.object(self.cog, '_close', AsyncMock(return_value=None)) as close, self.assertLogs(level='ERROR'):
            await self.cog.timeout_loop.coro(self.cog)
        self.assertEqual(close.await_args.args[0].id, 201)

    async def test_legacy_reset_resets_legacy_counter_without_advanced_panels(self):
        await db.execute('DELETE FROM ticket_panels WHERE guild_id=?', 1)
        await next_ticket_number(self.bot, 1)
        self.owner.guild_permissions.manage_guild = True
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, send=AsyncMock())
        await Tickets.t_reset.callback(self.tickets, ctx)
        view = ctx.send.await_args.kwargs['view']
        button = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Reset')
        interaction = SimpleNamespace(user=self.owner, guild_id=1, response=SimpleNamespace(defer=AsyncMock()),
                                      message=SimpleNamespace(delete=AsyncMock()), channel=SimpleNamespace(send=AsyncMock()))
        await button.callback(interaction)
        self.assertEqual((await db.fetchone('SELECT counter FROM ticket_panel_settings WHERE guild_id=?', 1))[0], 0)

    async def test_reset_rechecks_manager_permission(self):
        self.owner.guild_permissions.manage_guild = True
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, send=AsyncMock())
        await Tickets.t_reset.callback(self.tickets, ctx)
        button = next(item for item in ctx.send.await_args.kwargs['view'].walk_children() if getattr(item, 'label', None) == 'Confirm Reset')
        self.owner.guild_permissions.manage_guild = False
        interaction = SimpleNamespace(user=self.owner, guild_id=1,
                                      response=SimpleNamespace(send_message=AsyncMock()))
        await button.callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM ticket_config WHERE guild_id=?', 1))

    async def test_legacy_queue_does_not_delete_until_reconfirmed(self):
        await self.add_open_ticket()
        await db.execute('UPDATE tickets SET open=0 WHERE channel_id=200')
        await db.execute('UPDATE ticket_panel_tickets SET closed=1 WHERE channel_id=200')
        await db.execute('INSERT INTO ticket_pending_deletions (channel_id,guild_id,due) VALUES (200,1,0)')
        with patch.object(self.cog, 'transcript', new_callable=AsyncMock) as archive:
            await self.cog.process_pending_deletions(100)
            archive.assert_not_awaited()
            self.channel.delete.assert_not_awaited()
            await self.cog.delete_ticket(self.channel, self.owner)
        self.channel.delete.assert_awaited_once()

    async def test_scheduled_deletion_stops_after_repeated_failures_and_can_retry(self):
        await self.add_open_ticket()
        await db.execute('UPDATE tickets SET open=0 WHERE channel_id=?', 200)
        await db.execute('UPDATE ticket_panel_tickets SET closed=1 WHERE channel_id=?', 200)
        await db.execute('INSERT INTO ticket_pending_deletions (channel_id,guild_id,due,confirmed) VALUES (?,?,?,1)', 200, 1, 0)
        self.owner.guild_permissions.manage_guild = True
        for now in (0, 900, 1800, 2700, 3600):
            with patch.object(self.cog, 'transcript', AsyncMock(side_effect=ValueError('missing transcript channel'))):
                with self.assertLogs(level='ERROR'):
                    await self.cog.process_pending_deletions(now)
        row = await db.fetchone('SELECT attempts,due FROM ticket_pending_deletions WHERE channel_id=?', 200)
        self.assertEqual(row, (5, 2**63 - 1))
        self.channel.delete.assert_not_awaited()
        self.assertIn('deletion paused', self.channel.send.await_args.args[0])
        ctx = SimpleNamespace(author=self.owner, channel=self.channel, guild=self.guild, send=AsyncMock())
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        await Tickets.t_retrydelete.callback(self.tickets, ctx)
        self.assertEqual((await db.fetchone('SELECT attempts FROM ticket_pending_deletions WHERE channel_id=?', 200))[0], 0)

    async def test_close_without_transcript_keeps_channel_and_permissions(self):
        await self.add_open_ticket()
        await self.cog.close(self.channel, self.owner)
        self.channel.delete.assert_not_awaited()
        overwrite = self.channel.set_permissions.await_args.kwargs['overwrite']
        self.assertFalse(overwrite.view_channel)
        self.assertTrue(overwrite.attach_files)
        self.assertEqual((await db.fetchone('SELECT open FROM tickets WHERE channel_id=?', 200))[0], 0)
        self.assertNotIn(200, self.cog.active_channels)

    def close_interaction(self, custom_id='tp:close'):
        return SimpleNamespace(type=discord.InteractionType.component, guild=self.guild, guild_id=1,
                               channel_id=200, channel=self.channel, user=self.owner, data={'custom_id': custom_id},
                               response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                               followup=SimpleNamespace(send=AsyncMock()))

    async def test_closed_controls_recover_from_guild_history_and_reopen(self):
        self.owner.guild_permissions.manage_guild = True
        self.channel.overwrites_for = lambda _: discord.PermissionOverwrite(view_channel=False, send_messages=False)
        await db.execute('INSERT INTO ticket_panel_events VALUES (?,?,?,?,?,?,?,?)',
                         200, 1, 685, 2, '[]', 'Closed', 99, int(time.time()))
        interaction = self.close_interaction('tp:reopen')
        await self.cog.on_interaction(interaction)
        self.assertEqual((await self.cog.ticket(200))[10], 0)
        self.assertEqual(await db.fetchone('SELECT owner_id,number,open FROM tickets WHERE channel_id=200'), (2, 685, 1))
        interaction.followup.send.assert_awaited_once_with('Ticket reopened.', ephemeral=True)

    async def test_old_close_event_does_not_recover_channel_with_open_access(self):
        self.owner.guild_permissions.manage_guild = True
        self.channel.name = 'closed-0685'
        await db.execute('INSERT INTO ticket_panel_events VALUES (?,?,?,?,?,?,?,?)',
                         200, 1, 685, 2, '[]', 'Closed', 99, int(time.time()))
        interaction = self.close_interaction('tp:reopen')
        await self.cog.on_interaction(interaction)
        self.assertIsNone(await self.cog.ticket(200))
        self.channel.set_permissions.assert_not_awaited()

    async def test_source_topic_recovery_requires_manager_confirmation_then_keeps_ticket_closed(self):
        self.channel.name = 'closed-0685'
        self.channel.topic = 'xi-ticket:v1:123456789012345678:-:0685:1700000000000:closed'
        self.channel.overwrites_for = lambda _: discord.PermissionOverwrite(view_channel=False, send_messages=False)
        self.owner.guild_permissions.manage_guild = True
        interaction = self.close_interaction('ticket_delete:200')
        interaction.message = SimpleNamespace(author=self.guild.me, channel=self.channel, webhook_id=None)
        await self.cog.on_interaction(interaction)
        self.assertIsNone(await self.cog.ticket(200))
        view = interaction.response.send_message.await_args.kwargs['view']
        confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Recover Ticket')
        await confirm.callback(interaction)
        row = await self.cog.ticket(200)
        self.assertEqual((row[1], row[3], row[10]), (123456789012345678, 685, 1))
        self.channel.set_permissions.assert_not_awaited()
        self.channel.delete.assert_not_awaited()

    async def test_native_closed_ticket_recovery_stays_valid_after_confirmation_delay(self):
        self.channel.name = 'closed-0685'
        self.channel.topic = 'Ticket of Example (123456789012345678) · Support'
        self.channel.created_at = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
        self.channel.overwrites_for = lambda _: discord.PermissionOverwrite(view_channel=False, send_messages=False)
        self.owner.guild_permissions.manage_guild = True
        interaction = self.close_interaction('tp:transcript')
        interaction.message = SimpleNamespace(author=self.guild.me, channel=self.channel, webhook_id=None)
        with patch('cogs.ticketpanels.time.time', return_value=1800000000):
            await self.cog.on_interaction(interaction)
        view = interaction.response.send_message.await_args.kwargs['view']
        confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Recover Ticket')
        with patch('cogs.ticketpanels.time.time', return_value=1800000010):
            await confirm.callback(interaction)
        record = await self.cog.ticket(200)
        self.assertEqual((record[1], record[7], record[10]), (123456789012345678, int(self.channel.created_at.timestamp()), 1))

    async def test_untrusted_closed_channel_metadata_does_not_register_a_ticket(self):
        self.channel.name = 'closed-0685'
        self.channel.topic = 'xi-ticket:v1:123456789012345678:-:0685:1700000000000:closed'
        self.channel.overwrites_for = lambda _: discord.PermissionOverwrite(view_channel=False, send_messages=False)
        self.owner.guild_permissions.manage_guild = True
        interaction = self.close_interaction('tp:reopen')
        interaction.message = SimpleNamespace(author=Member(777, self.guild), channel=self.channel, webhook_id=None)
        await self.cog.on_interaction(interaction)
        self.assertIsNone(await self.cog.ticket(200))
        self.assertNotIn('view', interaction.response.send_message.await_args.kwargs)

    async def test_source_close_button_requires_confirmation_and_checks_ticket_channel(self):
        await self.add_open_ticket()
        wrong = self.close_interaction('ticket_close:201:2')
        await self.cog.on_interaction(wrong)
        self.assertIn('another ticket', wrong.response.send_message.await_args.args[0])
        old = self.close_interaction('ticket_close:200:2')
        await self.cog.on_interaction(old)
        old.response.send_message.assert_awaited_once()
        self.assertFalse((await self.cog.ticket(200))[10])
        confirmation = old.response.send_message.await_args.kwargs['view']
        old.response.edit_message = AsyncMock()
        old.edit_original_response = AsyncMock()
        await confirmation.children[0].callback(old)
        self.assertTrue((await self.cog.ticket(200))[10])

    async def test_source_ticket_state_import_preserves_local_closure_and_recovers_counter(self):
        from contextlib import closing
        import sqlite3
        from pathlib import Path
        from utils.postgres_preferences import apply_source, refresh_caches

        data = {'200': {'guildId': '1', 'creatorId': '2', 'panelIdx': None, 'ticketNum': '0066',
                        'openedAt': 1700000000000, 'lastActivity': 1700000010000,
                        'closed': False, 'creatorMsgSent': True, 'supportRoles': ['7']}}
        path = Path(db.DB_PATH)
        with closing(sqlite3.connect(path)) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM tickets').fetchone(), (0,))
        applied, unsupported = await asyncio.to_thread(apply_source, path, {'ticket_state': (json.dumps(data), 'v1')})
        self.assertFalse(unsupported)
        self.assertEqual(applied['ticket_state.record'], 1)
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        await refresh_caches(self.bot)
        self.assertIn(200, self.cog.active_channels)
        self.assertEqual(await db.fetchone('SELECT number,open FROM tickets WHERE channel_id=200'), (66, 1))
        self.assertEqual(await self.cog.next_number(1), 67)
        await self.cog.close(self.channel, self.owner)
        await asyncio.to_thread(apply_source, path, {'ticket_state': (json.dumps(data), 'v2')})
        self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (0,))

    async def test_source_category_button_reports_stale_label_and_opens_on_matching_label(self):
        panel_id = -4200000000000000000
        data = await self.add_imported_panel(panel_id)
        data['categories'] = [{'name': 'Support', 'emoji': ''}]
        await db.execute('UPDATE ticket_panels SET data=? WHERE id=?', json.dumps(data), panel_id)
        custom_id = 'ticket_create:1:0:0'
        old = self.close_interaction(custom_id)
        button = SimpleNamespace(custom_id=custom_id, label='Old category')
        old.message = SimpleNamespace(components=[SimpleNamespace(children=[button])])
        with patch('cogs.ticketpanels.legacy_panel_id', return_value=panel_id), patch.object(self.cog, 'open_ticket', AsyncMock()) as opened:
            await self.cog.on_interaction(old)
            opened.assert_not_awaited()
            button.label = 'Support'
            await self.cog.on_interaction(old)
            opened.assert_awaited_once_with(old, panel_id, 0, expected_version=category_version(data))

    async def test_closing_removes_a_departed_owners_stale_grant(self):
        await self.add_open_ticket()
        staff = Member(7, self.guild)
        staff.guild_permissions.manage_guild = True
        self.guild.get_member = lambda _: None
        not_found = discord.NotFound(SimpleNamespace(status=404, reason='Not Found'),
                                     {'code': 10007, 'message': 'Unknown Member'})
        http = SimpleNamespace(edit_channel_permissions=AsyncMock(side_effect=not_found),
                               delete_channel_permissions=AsyncMock())
        self.channel._state = SimpleNamespace(http=http)
        with patch.object(self.cog, 'transcript', AsyncMock()):
            await self.cog.close(self.channel, staff)
        http.delete_channel_permissions.assert_awaited_once_with(200, 2, reason='Remove departed ticket owner access')
        self.assertTrue((await self.cog.ticket(200))[10])

    async def test_missing_channel_does_not_count_as_departed_owner(self):
        await self.add_open_ticket()
        self.guild.get_member = lambda _: None
        not_found = discord.NotFound(SimpleNamespace(status=404, reason='Not Found'),
                                     {'code': 10003, 'message': 'Unknown Channel'})
        http = SimpleNamespace(edit_channel_permissions=AsyncMock(side_effect=not_found),
                               delete_channel_permissions=AsyncMock())
        self.channel._state = SimpleNamespace(http=http)
        i = self.close_interaction()
        await self.cog.on_interaction(i)
        self.assertFalse((await self.cog.ticket(200))[10])
        http.delete_channel_permissions.assert_not_awaited()

    async def test_old_close_button_closes_uncached_owner_and_uploads_real_transcript(self):
        await self.add_open_ticket(transcript_id=201)
        self.guild.get_member = lambda _: None
        http = SimpleNamespace(edit_channel_permissions=AsyncMock())
        self.channel._state = SimpleNamespace(http=http)

        async def history(**kwargs):
            yield SimpleNamespace(content='Ticket discussion', embeds=[], components=[], attachments=[],
                                  author=SimpleNamespace(bot=False, display_name='Owner', display_avatar=SimpleNamespace(url='')),
                                  created_at=datetime.datetime.now(datetime.timezone.utc))

        self.channel.history = history
        captured = []

        async def send(**kwargs):
            if 'file' in kwargs:
                self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (0,))
                file = kwargs['file']
                self.assertIn(b'Ticket discussion', file.fp.read())
                captured.append(file)

        self.channels[201] = SimpleNamespace(id=201, send=AsyncMock(side_effect=send))
        interaction = self.close_interaction()
        await self.cog.on_interaction(interaction)
        args = http.edit_channel_permissions.await_args.args
        self.assertEqual((args[0], args[1], args[4]), (200, 2, 1))
        self.assertTrue(discord.Permissions(int(args[2])).attach_files)
        self.assertTrue(discord.Permissions(int(args[3])).view_channel)
        self.channel.set_permissions.assert_not_awaited()
        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0].fp.closed)
        self.assertIn('transcript is in', str(interaction.followup.send.await_args.kwargs['view'].to_components()))
        self.assertTrue(interaction.followup.send.await_args.kwargs['ephemeral'])
        self.owner.send.assert_not_awaited()

    async def test_locked_permissions_keep_ticket_open_and_explain_button_and_shortcut(self):
        await self.add_open_ticket()
        self.channel.set_permissions.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        interaction = self.close_interaction()
        await self.cog.on_interaction(interaction)
        self.assertIn('Manage Roles', str(interaction.followup.send.await_args.kwargs['view'].to_components()))

        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, author=self.owner, send=AsyncMock())
        async def invoke(command):
            await command.callback(self.tickets, ctx)
        ctx.invoke = AsyncMock(side_effect=invoke)
        await Tickets.ticket_close_shortcut.callback(self.tickets, ctx)
        self.assertIn('Manage Roles', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (1,))
        self.assertFalse((await self.cog.ticket(200))[10])

    async def test_basic_close_button_reports_missing_archive_without_deleting(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number) VALUES (200,1,2,6)')
        interaction = self.close_interaction('tkt:close')
        with self.assertLogs(level='WARNING'):
            await self.tickets.on_interaction(interaction)
        self.assertIn('transcript was not posted', str(interaction.followup.send.await_args.kwargs['view'].to_components()))
        self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (0,))
        self.channel.delete.assert_not_awaited()

    async def test_rename_failure_does_not_prevent_closed_controls_or_archiving(self):
        await self.add_open_ticket(transcript_id=201)
        self.channels[201] = SimpleNamespace(id=201, send=AsyncMock())
        self.channel.edit.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(return_value=io.BytesIO(b'test'))), self.assertLogs(level='ERROR'):
            result = await self.cog.close(self.channel, self.owner)
        self.assertIs(result, ClosedTicket.ARCHIVED)
        self.assertIn('tp:reopen', str(self.channel.send.await_args.kwargs['view'].to_components()))

    async def test_new_activity_during_automatic_close_restores_permissions(self):
        await self.add_open_ticket()
        calls = 0
        async def changed(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                await db.execute('UPDATE ticket_panel_tickets SET creator_sent=1,last_activity=? WHERE channel_id=?', int(time.time()), 200)
        self.channel.set_permissions.side_effect = changed
        self.assertFalse(await self.cog._close(self.channel, self.owner, automatic=True))
        self.assertEqual(self.channel.set_permissions.await_count, 2)
        self.assertEqual((await db.fetchone('SELECT open FROM tickets WHERE channel_id=?', 200))[0], 1)

    async def test_failed_database_close_restores_permissions(self):
        await self.add_open_ticket(transcript_id=201)
        log = SimpleNamespace(id=201, send=AsyncMock())
        self.channels[201] = log
        @asynccontextmanager
        async def failing():
            raise RuntimeError('database unavailable')
            yield
        with patch.object(self.cog, 'transaction', failing):
            with self.assertRaises(RuntimeError):
                await self.cog.close(self.channel, self.owner)
        self.assertEqual(self.channel.set_permissions.await_count, 2)
        self.assertTrue(self.channel.set_permissions.await_args.kwargs['overwrite'].view_channel)
        self.assertEqual((await db.fetchone('SELECT open FROM tickets WHERE channel_id=?', 200))[0], 1)
        log.send.assert_not_awaited()

    async def test_manual_delete_requires_a_closed_and_archived_ticket(self):
        await self.add_open_ticket()
        with self.assertRaisesRegex(ValueError, 'Close the ticket'):
            await self.cog.delete_ticket(self.channel, self.owner)
        await self.cog.close(self.channel, self.owner)
        with self.assertRaisesRegex(ValueError, 'separate transcript channel'):
            await self.cog.delete_ticket(self.channel, self.owner)
        self.owner.send.assert_not_awaited()
        self.channel.delete.assert_not_awaited()

    async def test_transcript_log_displays_the_attached_html_file_after_close(self):
        await self.add_open_ticket(transcript_id=201)
        async def send(**kwargs):
            if 'file' in kwargs:
                self.assertTrue((await self.cog.ticket(200))[10])
                self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (0,))
        log = SimpleNamespace(id=201, send=AsyncMock(side_effect=send))
        self.channels[201] = log
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(return_value=io.BytesIO(b'test'))) as build:
            with self.assertRaisesRegex(ValueError, 'Close the ticket'):
                await self.cog.retry_transcript(self.channel)
            build.assert_not_awaited()
            await self.cog.close(self.channel, self.owner)
            self.assertFalse(await self.cog.retry_transcript(self.channel))
            build.assert_awaited_once()
        sent = next(call.kwargs for call in log.send.await_args_list if 'file' in call.kwargs)
        self.assertEqual(sent['file'].filename, 'transcript-200.html')
        files = [item for item in sent['view'].to_components() if item['type'] == 13]
        self.assertEqual(files[0]['file']['url'], 'attachment://transcript-200.html')
        self.assertFalse(sent['allowed_mentions'].everyone)
        self.owner.send.assert_not_awaited()
        self.assertNotIn('tp:transcript', str(self.cog.controls().to_components()))

    async def test_reopening_allows_a_new_transcript_only_after_the_next_close(self):
        await self.add_open_ticket(transcript_id=201)
        log = SimpleNamespace(id=201, send=AsyncMock())
        self.channels[201] = log
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(side_effect=lambda *a: io.BytesIO(b'test'))) as build:
            await self.cog.close(self.channel, self.owner)
            await self.cog.reopen(self.channel)
            with self.assertRaisesRegex(ValueError, 'Close the ticket'):
                await self.cog.retry_transcript(self.channel)
            await self.cog.close(self.channel, self.owner)
        self.assertEqual(build.await_count, 2)
        self.assertEqual(sum('file' in call.kwargs for call in log.send.await_args_list), 2)
        self.owner.send.assert_not_awaited()

    async def test_basic_close_does_not_delete_without_confirmation(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number) VALUES (200,1,2,6)')
        with patch.object(self.tickets, 'send_transcript', AsyncMock(return_value=True)), patch('cogs.tickets.asyncio.sleep', AsyncMock()):
            await self.tickets.close(self.channel, self.owner)
        self.channel.delete.assert_not_awaited()

    async def test_inactivity_does_not_schedule_unconfirmed_deletion(self):
        await self.add_open_ticket(transcript_id=201)
        self.channels[201] = SimpleNamespace(id=201, send=AsyncMock())
        data = initial_panel()
        data['delete_delay'] = 60
        await db.execute('UPDATE ticket_panels SET data=? WHERE id=1', json.dumps(data))
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(side_effect=lambda *a: io.BytesIO(b'test'))):
            await self.cog.timeout_loop.coro(self.cog)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM ticket_pending_deletions WHERE channel_id=200'))
        self.channel.delete.assert_not_awaited()

    async def test_legacy_close_archives_only_in_the_log_channel(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number) VALUES (200,1,2,6)')
        await db.execute('UPDATE ticket_config SET log_channel=201 WHERE guild_id=1')
        async def send(**kwargs):
            self.assertEqual(await db.fetchone('SELECT open FROM tickets WHERE channel_id=200'), (0,))
        log = SimpleNamespace(id=201, send=AsyncMock(side_effect=send))
        self.channels[201] = log
        with patch('cogs.tickets.transcript.build', AsyncMock(return_value=io.BytesIO(b'test'))), patch('cogs.tickets.asyncio.sleep', AsyncMock()):
            await self.tickets.close(self.channel, self.owner)
            self.assertFalse(await self.tickets.send_transcript(self.channel))
        self.owner.send.assert_not_awaited()
        log.send.assert_awaited_once()
        self.channel.delete.assert_not_awaited()

    async def test_recovery_uses_latest_owner_activity(self):
        opened = int(time.time()) - 2000
        await self.add_open_ticket(opened=opened)
        recent = SimpleNamespace(author=self.owner, created_at=datetime.datetime.fromtimestamp(opened + 1900, datetime.timezone.utc))
        async def history(**kwargs):
            self.assertFalse(kwargs['oldest_first'])
            yield recent
        self.channel.history = history
        await self.cog.recover_one(200, 1, 2, opened)
        row = await self.cog.ticket(200)
        self.assertEqual(row[8], opened + 1900)
        self.assertTrue(row[9])
        self.assertTrue(row[12])

    async def test_inactivity_archives_after_close_and_preserves_channel(self):
        await self.add_open_ticket(transcript_id=201)

        async def archive(**kwargs):
            if 'file' in kwargs:
                self.assertTrue((await self.cog.ticket(200))[10])
                self.channel.delete.assert_not_awaited()
        log = SimpleNamespace(id=201, send=AsyncMock(side_effect=archive))
        self.channels[201] = log
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(return_value=io.BytesIO(b'test'))):
            await self.cog.timeout_loop.coro(self.cog)
        self.assertEqual(sum('file' in call.kwargs for call in log.send.await_args_list), 1)
        self.channel.delete.assert_not_awaited()
        self.owner.send.assert_not_awaited()

    async def test_confirmed_delete_after_inactivity_respects_configured_delay(self):
        await self.add_open_ticket(transcript_id=201)
        data = initial_panel()
        data['delete_delay'] = 60
        await db.execute('UPDATE ticket_panels SET data=? WHERE id=1', json.dumps(data))
        self.channels[201] = SimpleNamespace(id=201, send=AsyncMock())
        now = int(time.time())
        with patch('cogs.ticketpanels.time.time', return_value=now), patch(
            'cogs.ticketpanels.transcript.build', AsyncMock(side_effect=lambda *args: io.BytesIO(b'test'))
        ):
            await self.cog.timeout_loop.coro(self.cog)
            self.channel.delete.assert_not_awaited()
            self.assertIsNone(await db.fetchone('SELECT 1 FROM ticket_pending_deletions WHERE channel_id=200'))
            self.assertEqual(await self.cog.delete_ticket(self.channel, self.owner), 60)
            self.assertEqual(await db.fetchone('SELECT due FROM ticket_pending_deletions WHERE channel_id=200'), (now + 60,))
            await self.cog.process_pending_deletions(now + 60)
        self.channel.delete.assert_awaited_once()

    async def test_failed_archive_never_deletes_inactive_ticket(self):
        await self.add_open_ticket(transcript_id=201)
        destination = SimpleNamespace(send=AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')))
        self.channels[201] = destination
        with patch('cogs.ticketpanels.transcript.build', AsyncMock(return_value=io.BytesIO(b'test'))), self.assertLogs(level='ERROR'):
            await self.cog.timeout_loop.coro(self.cog)
        self.channel.delete.assert_not_awaited()
        row = await self.cog.ticket(200)
        self.assertTrue(row[10])
        self.owner.send.assert_not_awaited()

    async def test_failed_recovery_initialization_cannot_close_tickets(self):
        await self.add_open_ticket()
        self.cog.recovery_ready = False
        with patch.object(self.cog, 'recover_activity', AsyncMock(side_effect=RuntimeError('database unavailable'))), self.assertLogs(level='ERROR'):
            await self.cog.timeout_loop.coro(self.cog)
        self.channel.set_permissions.assert_not_awaited()
        self.channel.delete.assert_not_awaited()

    async def test_deleting_legacy_channel_does_not_change_legacy_ticket_history(self):
        await db.execute('INSERT INTO tickets (channel_id,guild_id,owner_id,number,category_id) VALUES (?,?,?,?,NULL)', 300, 1, 2, 7)
        await self.cog.on_guild_channel_delete(SimpleNamespace(id=300, guild=self.guild))
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM tickets WHERE channel_id=?', 300))

    async def test_advanced_owner_cannot_add_users_but_legacy_behavior_is_preserved(self):
        await self.add_open_ticket()
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, channel=self.channel, send=AsyncMock())
        invited = Member(3, self.guild)
        await Tickets.t_adduser.callback(self.tickets, ctx, invited)
        self.channel.set_permissions.assert_not_awaited()
        await db.execute('DELETE FROM ticket_panel_tickets WHERE channel_id=?', 200)
        await Tickets.t_adduser.callback(self.tickets, ctx, invited)
        self.channel.set_permissions.assert_awaited_once()

    async def test_channel_specific_manage_channels_grants_advanced_support_only(self):
        staff = Member(3, self.guild)
        self.channel.permissions_for = lambda _: SimpleNamespace(manage_channels=True)
        self.assertFalse(await is_support(staff, 200))
        await self.add_open_ticket()
        self.assertTrue(await is_support(staff, 200))

    async def test_ticket_open_database_failure_receives_response(self):
        interaction = SimpleNamespace(type=discord.InteractionType.component, guild=self.guild,
            data={'custom_id': 'tp:open:1:0'}, response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()))
        with patch.object(self.cog, 'open_ticket', AsyncMock(side_effect=RuntimeError('database unavailable'))), self.assertLogs(level='ERROR'):
            await self.cog.on_interaction(interaction)
        interaction.followup.send.assert_awaited_once_with('Could not open the ticket.', ephemeral=True)

    async def test_ticket_create_command_uses_advanced_panel_once(self):
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, send=AsyncMock())
        await Tickets.t_create.callback(self.tickets, ctx)
        self.guild.create_text_channel.assert_awaited_once()
        ctx.send.assert_awaited_once()

    async def test_ticket_log_updates_both_systems_and_advanced_fallback(self):
        await self.add_open_ticket()
        log_channel = SimpleNamespace(id=201, mention='<#201>', permissions_for=lambda _: SimpleNamespace(view_channel=True, send_messages=True, attach_files=True))
        self.channels[201] = log_channel
        self.bot.get_cog = lambda name: self.cog if name == 'TicketPanels' else None
        ctx = SimpleNamespace(author=self.owner, guild=self.guild, send=AsyncMock())
        with patch('discord.ext.commands.TextChannelConverter.convert', AsyncMock(return_value=log_channel)):
            await Tickets.t_log.callback(self.tickets, ctx, '<#201>')
        self.assertEqual((await db.fetchone('SELECT log_channel FROM ticket_config WHERE guild_id=?', 1))[0], 201)
        self.assertEqual(await self.cog.destination(await self.cog.ticket(200)), 201)
        await Tickets.t_log.callback(self.tickets, ctx, 'off')
        self.assertIsNone(await self.cog.destination(await self.cog.ticket(200)))

    def test_timeout_requires_recovered_activity(self):
        now = int(time.time())
        row = (1, 2, 1, 6, 'Support', '[]', None, now - 2000, now - 2000, 0, 0, 0, 0)
        self.assertIsNone(self.cog.inactivity_reason(row, now, 15, 120))
        self.assertEqual(self.cog.inactivity_reason(row[:-1] + (1,), now, 15, 120), 'No response from ticket creator')
