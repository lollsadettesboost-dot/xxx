import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from cogs.channelcommands import ChannelCommands


class ChannelCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_nuke_waits_for_confirmation_and_clones_once(self):
        clone = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock(), send=AsyncMock())
        permissions = SimpleNamespace(manage_channels=True)
        channel = SimpleNamespace(position=4, clone=AsyncMock(return_value=clone), delete=AsyncMock(), permissions_for=Mock(return_value=permissions))
        ctx = SimpleNamespace(channel=channel)
        cog = ChannelCommands()
        with patch('cogs.channelcommands.send_confirm', new=AsyncMock()) as confirmation:
            await ChannelCommands.nuke.callback(cog, ctx)
        channel.clone.assert_not_awaited()
        callback = confirmation.await_args.args[3]
        interaction = SimpleNamespace(user=SimpleNamespace(), response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        await callback(interaction)
        await callback(interaction)
        channel.clone.assert_awaited_once()
        clone.edit.assert_awaited_once()
        channel.delete.assert_awaited_once()
        clone.send.assert_awaited_once()
        interaction.response.send_message.assert_awaited_once()
        self.assertTrue(ChannelCommands.nuke.checks)

    async def test_failed_replacement_rolls_back_clone(self):
        failure = discord.HTTPException(SimpleNamespace(status=403, reason='Forbidden'), 'failure')
        clone = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock(), send=AsyncMock())
        channel = SimpleNamespace(position=4, clone=AsyncMock(return_value=clone), delete=AsyncMock(side_effect=failure),
                                  permissions_for=Mock(return_value=SimpleNamespace(manage_channels=True)))
        with patch('cogs.channelcommands.send_confirm', new=AsyncMock()) as confirmation:
            await ChannelCommands.nuke.callback(ChannelCommands(), SimpleNamespace(channel=channel))
        interaction = SimpleNamespace(user=SimpleNamespace(), response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        await confirmation.await_args.args[3](interaction)
        clone.delete.assert_awaited_once()
        clone.send.assert_not_awaited()
        self.assertIn('original remains', interaction.followup.send.await_args.args[0])
