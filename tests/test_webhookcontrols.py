import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from cogs.webhookcontrols import WebhookControls


class WebhookControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_copycat_cleans_up_and_does_not_send_mentions(self):
        hook = SimpleNamespace(send=AsyncMock(), delete=AsyncMock())
        channel = SimpleNamespace(id=3, create_webhook=AsyncMock(return_value=hook))
        ctx = SimpleNamespace(channel=channel, guild=SimpleNamespace(id=1), author=SimpleNamespace(id=4), send=AsyncMock(), message=SimpleNamespace(delete=AsyncMock()))
        user = SimpleNamespace(id=2, display_name='Example', display_avatar=SimpleNamespace(url='https://example.com/avatar'))
        with self.assertLogs('moderation', level='INFO') as entries:
            await WebhookControls.copycat.callback(WebhookControls(), ctx, user, text='@everyone')
        self.assertIn('actor=4 target=2', entries.output[0])
        hook.send.assert_awaited_once()
        self.assertFalse(hook.send.await_args.kwargs['allowed_mentions'].everyone)
        hook.delete.assert_awaited_once()
        ctx.message.delete.assert_not_awaited()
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
        ctx = SimpleNamespace(channel=channel, guild=SimpleNamespace(me=object()), author=author, send=AsyncMock())
        with patch('cogs.webhookcontrols.discord.TextChannel', type(channel)):
            await WebhookControls.webhook_create.callback(WebhookControls(), ctx, 'name', channel)
        hook.delete.assert_awaited_once()
        self.assertNotIn('secret', str(ctx.send.await_args))

    async def test_listing_hides_unavailable_channels(self):
        visible = SimpleNamespace(name='Visible', channel_id=1, channel=SimpleNamespace(permissions_for=lambda user: SimpleNamespace(view_channel=True)))
        hidden = SimpleNamespace(name='Hidden', channel_id=2, channel=SimpleNamespace(permissions_for=lambda user: SimpleNamespace(view_channel=False)))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, webhooks=AsyncMock(return_value=[visible, hidden])), author=SimpleNamespace(id=2), send=AsyncMock())
        await WebhookControls.webhook_list.callback(WebhookControls(), ctx)
        output = str(ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Visible', output)
        self.assertNotIn('Hidden', output)


    async def test_create_reports_discord_rejection_for_selected_channel(self):
        channel = SimpleNamespace(create_webhook=AsyncMock(side_effect=discord.Forbidden(
            SimpleNamespace(status=403, reason='Forbidden'), 'no')),
            permissions_for=lambda user: SimpleNamespace(manage_webhooks=True))
        ctx = SimpleNamespace(channel=channel, guild=SimpleNamespace(me=object()), author=SimpleNamespace(send=AsyncMock()), send=AsyncMock())
        with patch('cogs.webhookcontrols.discord.TextChannel', type(channel)):
            await WebhookControls.webhook_create.callback(WebhookControls(), ctx, 'name', channel)
        ctx.author.send.assert_not_awaited()
        ctx.send.assert_awaited_once()

    async def test_copycat_reports_creation_failure(self):
        channel = SimpleNamespace(create_webhook=AsyncMock(side_effect=discord.Forbidden(
            SimpleNamespace(status=403, reason='Forbidden'), 'no')))
        ctx = SimpleNamespace(channel=channel, author=object(), send=AsyncMock())
        await WebhookControls.copycat.callback(WebhookControls(), ctx, object(), text='hello')
        ctx.send.assert_awaited_once()

    async def test_webhooks_are_not_deleted_without_confirmation(self):
        hooks = [SimpleNamespace(id=2, delete=AsyncMock())]
        perms = discord.Permissions(manage_webhooks=True)
        channel = SimpleNamespace(id=3, webhooks=AsyncMock(return_value=hooks), permissions_for=lambda _: perms)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, me=object()), channel=channel, author=SimpleNamespace(id=4), send=AsyncMock())
        await WebhookControls.webhook_delete.callback(WebhookControls(), ctx)
        hooks[0].delete.assert_not_awaited()
        self.assertIn('1', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_paginated_list_reaches_past_previous_limit(self):
        channel = SimpleNamespace(permissions_for=lambda _: discord.Permissions(view_channel=True))
        hooks = [SimpleNamespace(name=f'Hook {i:02}', channel_id=5, channel=channel) for i in range(41)]
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, webhooks=AsyncMock(return_value=hooks)),
                              author=SimpleNamespace(id=2), send=AsyncMock())
        await WebhookControls.webhook_list.callback(WebhookControls(), ctx)
        view = ctx.send.await_args.kwargs['view']
        view.page = view.pages - 1
        view.render()
        self.assertIn('Hook 40', str(view.to_components()))

    async def test_delete_protects_notification_hooks_and_handles_double_click(self):
        normal = SimpleNamespace(id=2, delete=AsyncMock())
        protected = SimpleNamespace(id=3, delete=AsyncMock())
        added_after_prompt = SimpleNamespace(id=9, delete=AsyncMock())
        perms = discord.Permissions(manage_webhooks=True)
        channel = SimpleNamespace(id=7, webhooks=AsyncMock(side_effect=[
            [normal, protected], [normal, protected, added_after_prompt]]), permissions_for=lambda _: perms)
        author = SimpleNamespace(id=4)
        guild = SimpleNamespace(id=1, me=object())
        ctx = SimpleNamespace(guild=guild, channel=channel, author=author, send=AsyncMock())
        interaction = SimpleNamespace(user=author, permissions=perms,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()))
        with patch('cogs.webhookcontrols.db.conn', object()), patch(
            'cogs.webhookcontrols.db.fetchone', new=AsyncMock(return_value=(1,))
        ), patch('cogs.webhookcontrols.db.fetchall', new=AsyncMock(return_value=[(3,)])):
            await WebhookControls.webhook_delete.callback(WebhookControls(), ctx)
            view = ctx.send.await_args.kwargs['view']
            confirm = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Delete Webhooks')
            await asyncio.gather(confirm.callback(interaction), confirm.callback(interaction))
        normal.delete.assert_awaited_once()
        protected.delete.assert_not_awaited()
        added_after_prompt.delete.assert_not_awaited()

    async def test_create_checks_bot_permission_in_selected_channel(self):
        author, bot_member = SimpleNamespace(send=AsyncMock()), object()
        channel = SimpleNamespace(create_webhook=AsyncMock(), permissions_for=lambda member:
                                  discord.Permissions(manage_webhooks=member is author))
        ctx = SimpleNamespace(channel=channel, guild=SimpleNamespace(me=bot_member), author=author, send=AsyncMock())
        with patch('cogs.webhookcontrols.discord.TextChannel', type(channel)):
            await WebhookControls.webhook_create.callback(WebhookControls(), ctx, 'name', channel)
        channel.create_webhook.assert_not_awaited()
        ctx.send.assert_awaited_once()

    async def test_copycat_sends_through_the_parent_into_the_thread(self):
        class Parent:
            id = 1
            permissions_for = staticmethod(lambda _: discord.Permissions(manage_webhooks=True))
        class Thread:
            id = 3
            permissions_for = staticmethod(lambda _: discord.Permissions(send_messages_in_threads=True))

        hook = SimpleNamespace(send=AsyncMock(), delete=AsyncMock())
        thread = Thread()
        thread.parent = Parent()
        thread.parent.create_webhook = AsyncMock(return_value=hook)
        author = SimpleNamespace(id=4)
        ctx = SimpleNamespace(channel=thread, guild=SimpleNamespace(id=1, me=object()), author=author, send=AsyncMock())
        user = SimpleNamespace(id=5, display_name='Example', display_avatar=SimpleNamespace(url='https://example.com/avatar'))
        with patch('cogs.webhookcontrols.discord.Thread', Thread), patch('cogs.webhookcontrols.discord.TextChannel', Parent):
            await WebhookControls.copycat.callback(WebhookControls(), ctx, user, text='hello')
        self.assertIs(hook.send.await_args.kwargs['thread'], thread)
        hook.delete.assert_awaited_once()
