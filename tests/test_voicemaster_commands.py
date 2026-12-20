import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from cogs.voicemaster import VoiceMaster
from utils import db


class VoiceMasterCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.cog = VoiceMaster(None)
        await self.cog.cog_load()
        self.guild = SimpleNamespace(id=1, default_role=object())
        self.channel = SimpleNamespace(id=10, members=[], overwrites_for=lambda _: discord.PermissionOverwrite(view_channel=True),
                                       set_permissions=AsyncMock(), edit=AsyncMock())
        self.owner = SimpleNamespace(id=2, bot=False, voice=SimpleNamespace(channel=self.channel), move_to=AsyncMock())
        self.other = SimpleNamespace(id=3, bot=False, voice=SimpleNamespace(channel=self.channel), move_to=AsyncMock())
        self.channel.members = [self.owner, self.other]
        self.ctx = SimpleNamespace(author=self.owner, guild=self.guild, send=AsyncMock())
        await db.execute('INSERT INTO vm_channels VALUES (?,?,?)', 10, 1, 2)

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_owner_can_lock_and_other_member_cannot(self):
        await VoiceMaster.vm_lock_text.callback(self.cog, self.ctx)
        overwrite = self.channel.set_permissions.await_args.kwargs['overwrite']
        self.assertFalse(overwrite.connect)
        self.assertTrue(overwrite.view_channel)
        self.channel.set_permissions.reset_mock()
        self.ctx.author = self.other
        await VoiceMaster.vm_lock_text.callback(self.cog, self.ctx)
        self.channel.set_permissions.assert_not_awaited()

    async def test_concurrent_claims_only_one_succeeds(self):
        third = SimpleNamespace(id=4, bot=False, voice=SimpleNamespace(channel=self.channel))
        self.channel.members = [self.other, third]
        first = SimpleNamespace(author=self.other, guild=self.guild, send=AsyncMock())
        second = SimpleNamespace(author=third, guild=self.guild, send=AsyncMock())
        await asyncio.gather(VoiceMaster.vm_claim_text.callback(self.cog, first),
                             VoiceMaster.vm_claim_text.callback(self.cog, second))
        owner = (await db.fetchone('SELECT owner_id FROM vm_channels WHERE channel_id=?', 10))[0]
        self.assertIn(owner, (3, 4))
        other_response = second.send if owner == 3 else first.send
        self.assertIn('still in the channel', str(other_response.await_args.kwargs['view'].to_components()))

    async def test_transfer_updates_controls_and_kick_only_disconnects(self):
        await VoiceMaster.vm_kick_text.callback(self.cog, self.ctx, self.other)
        self.other.move_to.assert_awaited_once()
        self.channel.set_permissions.assert_not_awaited()
        await VoiceMaster.vm_transfer_text.callback(self.cog, self.ctx, self.other)
        self.assertEqual((await db.fetchone('SELECT owner_id FROM vm_channels WHERE channel_id=?', 10))[0], 3)
        self.assertIn('permissions are unchanged', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        await VoiceMaster.vm_rename_text.callback(self.cog, self.ctx, name='changed')
        self.channel.edit.assert_not_awaited()

    async def test_component_and_text_claim_share_ownership_lock(self):
        third = SimpleNamespace(id=4, bot=False, voice=SimpleNamespace(channel=self.channel))
        self.channel.members = [self.other, third]
        text_ctx = SimpleNamespace(author=self.other, guild=self.guild, send=AsyncMock())
        interaction = SimpleNamespace(type=discord.InteractionType.component, guild=self.guild, user=third,
            data={'custom_id': 'vm:claim'}, response=SimpleNamespace(send_message=AsyncMock()))
        await asyncio.gather(VoiceMaster.vm_claim_text.callback(self.cog, text_ctx), self.cog.on_interaction(interaction))
        current = (await db.fetchone('SELECT owner_id FROM vm_channels WHERE channel_id=?', 10))[0]
        if current == 3:
            self.assertIn('still in the channel', interaction.response.send_message.await_args.args[0])
        else:
            self.assertEqual(current, 4)
            self.assertIn('still in the channel', str(text_ctx.send.await_args.kwargs['view'].to_components()))


if __name__ == '__main__':
    unittest.main()
