import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.webhookcontrols import WebhookControls


class WebhookControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_copycat_cleans_up_and_does_not_send_mentions(self):
        hook = SimpleNamespace(send=AsyncMock(), delete=AsyncMock())
        channel = SimpleNamespace(create_webhook=AsyncMock(return_value=hook))
        ctx = SimpleNamespace(channel=channel, author=object(), send=AsyncMock(), message=SimpleNamespace(delete=AsyncMock()))
        user = SimpleNamespace(display_name='Example', display_avatar=SimpleNamespace(url='https://example.com/avatar'))
        await WebhookControls.copycat.callback(WebhookControls(), ctx, user, text='@everyone')
        hook.send.assert_awaited_once()
        self.assertFalse(hook.send.await_args.kwargs['allowed_mentions'].everyone)
        hook.delete.assert_awaited_once()
        ctx.message.delete.assert_awaited_once()
        ctx.send.assert_not_awaited()

    async def test_copycat_keeps_command_when_sending_fails(self):
        failure = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        hook = SimpleNamespace(send=AsyncMock(side_effect=failure), delete=AsyncMock())
        ctx = SimpleNamespace(channel=SimpleNamespace(create_webhook=AsyncMock(return_value=hook)), author=object(),
                              send=AsyncMock(), message=SimpleNamespace(delete=AsyncMock()))
        user = SimpleNamespace(display_name='Example', display_avatar=SimpleNamespace(url='https://example.com/avatar'))
        await WebhookControls.copycat.callback(WebhookControls(), ctx, user, text='hello')
        hook.delete.assert_awaited_once()
        ctx.message.delete.assert_not_awaited()
        ctx.send.assert_awaited_once()

    async def test_creation_uses_dm_and_removes_hook_if_dm_fails(self):
        hook = SimpleNamespace(url='https://example.com/secret', delete=AsyncMock())
        channel = SimpleNamespace(create_webhook=AsyncMock(return_value=hook), permissions_for=lambda user: SimpleNamespace(manage_webhooks=True))
        author = SimpleNamespace(send=AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')))
        ctx = SimpleNamespace(channel=channel, author=author, send=AsyncMock())
        with patch('cogs.webhookcontrols.discord.TextChannel', type(channel)):
            await WebhookControls.webhook_create.callback(WebhookControls(), ctx, 'name', channel)
        hook.delete.assert_awaited_once()
        self.assertNotIn('secret', str(ctx.send.await_args))

    async def test_listing_hides_unavailable_channels(self):
        visible = SimpleNamespace(name='Visible', channel_id=1, channel=SimpleNamespace(permissions_for=lambda user: SimpleNamespace(view_channel=True)))
        hidden = SimpleNamespace(name='Hidden', channel_id=2, channel=SimpleNamespace(permissions_for=lambda user: SimpleNamespace(view_channel=False)))
        ctx = SimpleNamespace(guild=SimpleNamespace(webhooks=AsyncMock(return_value=[visible, hidden])), author=object(), send=AsyncMock())
        await WebhookControls.webhook_list.callback(WebhookControls(), ctx)
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Visible', output)
        self.assertNotIn('Hidden', output)
