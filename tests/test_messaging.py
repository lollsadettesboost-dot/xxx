import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.messaging import Messaging


class MessagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_massdm_waits_for_confirmation_and_skips_bots(self):
        human = SimpleNamespace(bot=False, send=AsyncMock())
        bot_member = SimpleNamespace(bot=True, send=AsyncMock())
        role = SimpleNamespace(name='Members', members=[human, bot_member])
        guild = SimpleNamespace(name='Server', chunked=True)
        ctx = SimpleNamespace(guild=guild, channel=SimpleNamespace(id=55), send=AsyncMock())
        cog = Messaging(SimpleNamespace())
        cog.create_massdm = AsyncMock(return_value=True)
        with patch('cogs.messaging.send_confirm', new=AsyncMock()) as confirm:
            await Messaging.massdm.callback(cog, ctx, role, text='Hello')
        human.send.assert_not_awaited()
        callback = confirm.await_args.args[3]
        interaction = SimpleNamespace(user=SimpleNamespace(guild_permissions=SimpleNamespace(administrator=True)),
                                      response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(delete=AsyncMock()))
        await callback(interaction)
        await callback(interaction)
        cog.create_massdm.assert_awaited_once_with(guild, 55, 'Hello', [human])
        human.send.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        bot_member.send.assert_not_awaited()
        self.assertTrue(Messaging.massdm.checks)

    async def test_embed_and_reaction_use_one_response(self):
        target = SimpleNamespace(embeds=[discord.Embed(title='Hello')], add_reaction=AsyncMock())
        ctx = SimpleNamespace(channel=SimpleNamespace(fetch_message=AsyncMock(return_value=target)), send=AsyncMock())
        cog = Messaging(SimpleNamespace())
        await Messaging.copyembed.callback(cog, ctx, 1)
        self.assertIn('Hello', str(ctx.send.await_args.kwargs['view'].to_components()))
        ctx.send.reset_mock()
        await Messaging.react.callback(cog, ctx, 1, '⭐')
        target.add_reaction.assert_awaited_once_with('⭐')
        ctx.send.assert_awaited_once()
        self.assertTrue(Messaging.react.checks and Messaging.unreact.checks)

    async def test_editbot_supports_components_v2(self):
        bot_message = SimpleNamespace(author=SimpleNamespace(id=42), flags=SimpleNamespace(components_v2=True), edit=AsyncMock())
        async def history(limit):
            yield bot_message
        ctx = SimpleNamespace(channel=SimpleNamespace(history=history), message=SimpleNamespace(delete=AsyncMock()), send=AsyncMock())
        cog = Messaging(SimpleNamespace(user=SimpleNamespace(id=42)))
        await Messaging.editbot.callback(cog, ctx, text='Updated')
        self.assertIn('view', bot_message.edit.await_args.kwargs)
        ctx.message.delete.assert_awaited_once()
        self.assertTrue(Messaging.editbot.checks and Messaging.deletebot.checks)
