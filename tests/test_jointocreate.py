import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.voicemaster import VoiceMaster
from utils import db


class JoinToCreateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = VoiceMaster(None)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), send=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_shortcut_uses_existing_channel_and_off_does_not_delete_it(self):
        channel = SimpleNamespace(id=5, category_id=9, mention='<#5>', delete=AsyncMock())
        with patch('discord.ext.commands.VoiceChannelConverter.convert', AsyncMock(return_value=channel)):
            await VoiceMaster.jointocreate.callback(self.cog, self.ctx, '<#5>')
        config = await self.cog.cfg(1)
        self.assertEqual((config[0], config[1], config[5]), (9, 5, 1))
        await VoiceMaster.jointocreate.callback(self.cog, self.ctx, 'off')
        self.assertIsNone(await self.cog.cfg(1))
        channel.delete.assert_not_awaited()

    async def test_shortcut_does_not_overwrite_regular_setup(self):
        await db.execute('INSERT INTO vm_config (guild_id, creator_id) VALUES (?, ?)', 1, 77)
        with patch('discord.ext.commands.VoiceChannelConverter.convert', AsyncMock()) as convert:
            await VoiceMaster.jointocreate.callback(self.cog, self.ctx, '<#5>')
            await VoiceMaster.jointocreate.callback(self.cog, self.ctx, 'off')
        self.assertEqual((await self.cog.cfg(1))[1], 77)
        convert.assert_not_awaited()

    async def test_owned_empty_channel_is_removed_after_shortcut_is_disabled(self):
        await db.execute('INSERT INTO vm_channels VALUES (?, ?, ?)', 10, 1, 2)
        channel = SimpleNamespace(id=10, members=[], delete=AsyncMock())
        member = SimpleNamespace(guild=SimpleNamespace(id=1))
        await self.cog.on_voice_state_update(member, SimpleNamespace(channel=channel), SimpleNamespace(channel=None))
        channel.delete.assert_awaited_once()
        self.assertIsNone(await db.fetchone('SELECT 1 FROM vm_channels WHERE channel_id=?', 10))

    async def test_failed_channel_deletion_keeps_tracking(self):
        await db.execute('INSERT INTO vm_channels VALUES (?, ?, ?)', 10, 1, 2)
        failure = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        channel = SimpleNamespace(id=10, members=[], delete=AsyncMock(side_effect=failure))
        member = SimpleNamespace(guild=SimpleNamespace(id=1))
        await self.cog.on_voice_state_update(member, SimpleNamespace(channel=channel), SimpleNamespace(channel=None))
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM vm_channels WHERE channel_id=?', 10))

    async def test_voice_state_change_in_creator_does_not_create_a_second_channel(self):
        await db.execute('INSERT INTO vm_config (guild_id, creator_id) VALUES (?, ?)', 1, 77)
        guild = SimpleNamespace(id=1, create_voice_channel=AsyncMock())
        member = SimpleNamespace(guild=guild)
        creator = SimpleNamespace(id=77)
        await self.cog.on_voice_state_update(member, SimpleNamespace(channel=creator), SimpleNamespace(channel=creator))
        guild.create_voice_channel.assert_not_awaited()

    async def test_stale_reset_cannot_delete_new_configuration(self):
        await db.execute('INSERT INTO vm_config (guild_id, creator_id) VALUES (?, ?)', 1, 77)
        self.ctx.author = SimpleNamespace(id=2)
        await VoiceMaster.vm_reset.callback(self.cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        button = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Confirm Reset')
        await db.execute('UPDATE vm_config SET creator_id=? WHERE guild_id=?', 88, 1)
        interaction = SimpleNamespace(user=SimpleNamespace(id=2, guild_permissions=SimpleNamespace(manage_guild=True)),
                                      guild_id=1, response=SimpleNamespace(send_message=AsyncMock()))
        await button.callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        self.assertEqual((await self.cog.cfg(1))[1], 88)
