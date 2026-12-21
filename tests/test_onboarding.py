import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from cogs.automod import Automod
from cogs.onboarding import AutomaticSetup, FILTERS, Onboarding, welcome_card
from cogs.security import Security
from cogs.voicemaster import VoiceMaster, interface
from utils import db


class OnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cogs = {}
        self.bot = NS(get_cog=self.cogs.get)
        self.cog = Onboarding(self.bot)
        await self.cog.cog_load()
        self.guild = NS(id=1, name='Sample', owner_id=2, get_channel=lambda _: None,
                        me=NS(guild_permissions=discord.Permissions.all(), id=20))
        self.user = NS(id=2, guild_permissions=discord.Permissions(administrator=True))
        self.progress = NS(edit=AsyncMock())
        self.channel = NS(send=AsyncMock(return_value=self.progress))
        self.cogs['Automod'] = Automod(self.bot)
        await self.cogs['Automod'].cog_load()
        self.cogs['Security'] = Security(self.bot)
        await self.cogs['Security'].cog_load()

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    def interaction(self):
        return NS(user=self.user, guild_id=self.guild.id, guild=self.guild,
                  channel=self.channel, response=NS(defer=AsyncMock(), send_message=AsyncMock()),
                  edit_original_response=AsyncMock())

    async def test_public_controls_and_modal_serialize(self):
        welcome = welcome_card(self.guild, '?').to_components()
        self.assertIn('onboard:setup', str(welcome))
        self.assertIn('?voicemaster setup', str(welcome))
        normal = AutomaticSetup(self.cog, self.interaction(), True).to_dict()
        self.assertEqual([part['label'] for part in normal['components']],
                         ['What should I set up?', 'Log channel', 'VoiceMaster category', 'How should tickets open?', 'Persona'])
        restricted = AutomaticSetup(self.cog, self.interaction(), False).to_dict()
        self.assertNotIn('Antinuke', str(restricted))
        self.assertEqual([part['component']['type'] for part in normal['components']], [3, 8, 8, 3, 3])

    async def test_concurrent_submit_is_used_once_and_options_are_persisted(self):
        one, two = self.interaction(), self.interaction()
        await asyncio.gather(*(self.cog.run_setup(i, ['filters', 'antinuke'], None, None, 'cute') for i in (one, two)))
        self.channel.send.assert_awaited_once()
        self.assertEqual(await Onboarding(self.bot).completed(1), ('cute',))
        cfg = await self.cogs['Automod'].cfg(1)
        self.assertEqual(cfg['modules'], FILTERS)
        self.assertEqual(await db.fetchone('SELECT enabled,punishment FROM antinuke WHERE guild_id=1'), (1, 'warn'))
        results = [str(i.edit_original_response.await_args.kwargs['view'].to_components()) for i in (one, two)]
        self.assertEqual(sum('already used' in result for result in results), 1)
        self.assertEqual(sum('setup complete ♡' in result for result in results), 1)

    async def test_keeps_existing_filters_and_rechecks_antinuke_owner(self):
        await db.execute("INSERT INTO automod (guild_id,enabled,modules,punishment) VALUES (1,0,'[\"link\"]','kick')")
        self.user.id = 3
        i = self.interaction()
        await self.cog.run_setup(i, ['filters', 'antinuke'], None, None, 'default')
        cfg = await self.cogs['Automod'].cfg(1)
        self.assertEqual((cfg['enabled'], cfg['modules'], cfg['punishment']), (False, ['link'], 'kick'))
        self.assertIsNone(await db.fetchone('SELECT enabled FROM antinuke WHERE guild_id=1'))
        self.assertIsNone(await self.cog.completed(1))
        self.assertIn('extra owner', str(i.edit_original_response.await_args.kwargs['view'].to_components()))

    async def test_warn_does_not_delete_mass_mentions_or_ban(self):
        await db.execute("INSERT INTO antinuke VALUES (1, 1, 'warn')")
        await db.execute("INSERT INTO antinuke_source_options VALUES (1, 1, 1)")
        self.bot.user = NS(id=20, name='liability')
        self.guild.ban = AsyncMock()
        message = NS(guild=self.guild, author=NS(id=99, bot=False), mention_everyone=True, delete=AsyncMock())
        with self.assertLogs(level='WARNING') as logs:
            await self.cogs['Security'].on_message(message)
        self.assertIn('AntiNuke alert', logs.output[0])
        message.delete.assert_not_awaited()
        self.guild.ban.assert_not_awaited()
        self.assertFalse(await self.cogs['Security'].recovery_enabled(1))

    async def test_voice_controls_apply_to_the_owner_and_delete_requires_fresh_ownership(self):
        cog = VoiceMaster(self.bot)
        await cog.cog_load()
        vc = NS(id=42, user_limit=1, edit=AsyncMock(), delete=AsyncMock())
        self.guild.default_role = object()
        self.user.voice = NS(channel=vc)
        await db.execute('INSERT INTO vm_channels VALUES (42,1,2)')
        i = self.interaction()
        i.type = discord.InteractionType.component
        i.data = {'custom_id': 'vm:increase'}
        await cog.on_interaction(i)
        vc.edit.assert_awaited_once_with(user_limit=2)
        i.data = {'custom_id': 'vm:delete'}
        await cog.on_interaction(i)
        view = i.response.send_message.await_args.kwargs['view']
        confirm = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button))
        await db.execute('UPDATE vm_channels SET owner_id=3 WHERE channel_id=42')
        await confirm.callback(i)
        vc.delete.assert_not_awaited()
        await db.execute('UPDATE vm_channels SET owner_id=2 WHERE channel_id=42')
        await confirm.callback(i)
        vc.delete.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT owner_id FROM vm_channels WHERE channel_id=42'))

    async def test_voice_legend_and_buttons_share_exact_emojis_and_order(self):
        children = interface().to_components()[0]['components']
        buttons = [button for row in children if row['type'] == 1 for button in row['components']]
        self.assertEqual([button['custom_id'] for button in buttons],
                         [f'vm:{name}' for name in ('lock', 'unlock', 'hide', 'unhide', 'rename',
                                                   'claim', 'increase', 'decrease', 'delete', 'info')])
        legend = children[2]['content'].splitlines()[1:]
        for line, button in zip(legend, buttons, strict=True):
            self.assertNotIn('label', button)
            self.assertTrue(line.startswith(f"> {button['emoji']['name']} — "))

    async def test_voice_setup_only_removes_resources_it_created(self):
        cog = VoiceMaster(self.bot)
        await cog.cog_load()
        self.guild.default_role = object()
        category = NS(id=40, overwrites={self.guild.default_role: discord.PermissionOverwrite(view_channel=False)},
                      delete=AsyncMock())
        creator = NS(id=41, delete=AsyncMock())
        destination = NS(id=42, send=AsyncMock(side_effect=RuntimeError('send failed')), delete=AsyncMock())
        self.guild.create_voice_channel = AsyncMock(return_value=creator)
        self.guild.create_text_channel = AsyncMock(return_value=destination)
        with self.assertRaisesRegex(RuntimeError, 'send failed'):
            await cog.setup_workspace(self.guild, category)
        self.assertIsNone(await cog.cfg(self.guild.id))
        destination.delete.assert_awaited_once()
        creator.delete.assert_awaited_once()
        category.delete.assert_not_awaited()
        destination.send.side_effect = None
        self.assertIs(await cog.setup_workspace(self.guild, category), creator)
        state = await db.fetchone('SELECT owns_category FROM vm_config WHERE guild_id=?', self.guild.id)
        self.assertEqual(state, (0,))
        overwrite = self.guild.create_text_channel.await_args.kwargs['overwrites'][self.guild.default_role]
        self.assertFalse(overwrite.view_channel)
        self.assertFalse(overwrite.send_messages)
