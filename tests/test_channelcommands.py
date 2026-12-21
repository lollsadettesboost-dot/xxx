import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from cogs.channelcommands import ChannelCommands, NukeConfirm


class ChannelCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_topic_without_text_is_read_only_and_clear_is_explicit(self):
        channel = Mock(spec=discord.TextChannel)
        channel.topic = None
        channel.mention = '<#123>'
        channel.edit = AsyncMock()
        ctx = SimpleNamespace(channel=channel, author=SimpleNamespace(id=10), send=AsyncMock())
        await ChannelCommands.topic.callback(ChannelCommands(), ctx)
        channel.edit.assert_not_awaited()
        self.assertIn("doesn't have a topic", str(ctx.send.await_args.kwargs['view'].to_components()))
        channel.topic = 'A topic'
        await ChannelCommands.topic.callback(ChannelCommands(), ctx)
        channel.edit.assert_not_awaited()
        self.assertIn('A topic', str(ctx.send.await_args.kwargs['view'].to_components()))
        await ChannelCommands.topic.callback(ChannelCommands(), ctx, text='--clear')
        self.assertIsNone(channel.edit.await_args.kwargs['topic'])

    async def test_nuke_waits_for_confirmation_and_clones_once(self):
        clone = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock(), send=AsyncMock())
        permissions = SimpleNamespace(manage_channels=True)
        channel = SimpleNamespace(position=4, clone=AsyncMock(return_value=clone), delete=AsyncMock(), permissions_for=Mock(return_value=permissions))
        ctx = SimpleNamespace(channel=channel, author=SimpleNamespace(id=10), guild=SimpleNamespace(id=20), send=AsyncMock())
        cog = ChannelCommands()
        await ChannelCommands.nuke.callback(cog, ctx)
        channel.clone.assert_not_awaited()
        view = ctx.send.await_args.kwargs['view']
        self.assertIsInstance(view, NukeConfirm)
        self.assertEqual(view.timeout, 600)
        self.assertIn('message history deleted', str(view.to_components()))
        self.assertEqual(view.confirm.style, discord.ButtonStyle.danger)
        interaction = SimpleNamespace(user=SimpleNamespace(id=10), guild_id=20, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        self.assertTrue(await view.interaction_check(interaction))
        outsider = SimpleNamespace(user=SimpleNamespace(id=11), guild_id=20,
                                   response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(outsider))
        await view.confirm.callback(interaction)
        await view.confirm.callback(interaction)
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
        ctx = SimpleNamespace(channel=channel, author=SimpleNamespace(id=10), guild=SimpleNamespace(id=20), send=AsyncMock())
        await ChannelCommands.nuke.callback(ChannelCommands(), ctx)
        view = ctx.send.await_args.kwargs['view']
        interaction = SimpleNamespace(user=SimpleNamespace(id=10), guild_id=20, response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        await view.confirm.callback(interaction)
        clone.delete.assert_awaited_once()
        clone.send.assert_not_awaited()
        self.assertIn('original remains', interaction.followup.send.await_args.args[0])

    async def test_cancel_and_expiry_do_not_replace_channel(self):
        channel = SimpleNamespace(clone=AsyncMock())
        message = SimpleNamespace(edit=AsyncMock())
        ctx = SimpleNamespace(channel=channel, author=SimpleNamespace(id=10), guild=SimpleNamespace(id=20),
                              send=AsyncMock(return_value=message))
        await ChannelCommands.nuke.callback(ChannelCommands(), ctx)
        view = ctx.send.await_args.kwargs['view']
        await view.on_timeout()
        self.assertTrue(view.confirm.disabled)
        self.assertTrue(view.cancel.disabled)
        message.edit.assert_awaited_once_with(view=view)
        channel.clone.assert_not_awaited()

        await ChannelCommands.nuke.callback(ChannelCommands(), ctx)
        view = ctx.send.await_args.kwargs['view']
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        await view.cancel.callback(interaction)
        self.assertIn('cancelled', str(interaction.response.edit_message.await_args.kwargs['view'].to_components()))
        channel.clone.assert_not_awaited()
