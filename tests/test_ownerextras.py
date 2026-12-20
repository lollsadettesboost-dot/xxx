import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.ownerextras import OwnerExtras


class OwnerExtraTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_export_is_sent_privately(self):
        self.assertTrue(OwnerExtras.database.checks and OwnerExtras.database_export.checks and OwnerExtras.database_tickets.checks)
        ctx = SimpleNamespace(author=SimpleNamespace(send=AsyncMock()), send=AsyncMock())
        with patch('cogs.ownerextras.backup_zip', return_value=(io.BytesIO(b'backup'), 1)):
            await OwnerExtras.database_export.callback(OwnerExtras(None), ctx)
        self.assertIn('file', ctx.author.send.await_args.kwargs)
        self.assertNotIn('file', ctx.send.await_args.kwargs)

    async def test_eval_uses_existing_guard_and_implementation(self):
        dev = object()
        ctx = SimpleNamespace(send=AsyncMock())
        cog = OwnerExtras(SimpleNamespace(get_cog=lambda name: dev))
        run = AsyncMock()
        panel = SimpleNamespace(dev_py=SimpleNamespace(callback=run))
        with patch('cogs.ownerextras.EXEC_ON', False), patch('cogs.ownerextras.DevPanel', panel):
            await OwnerExtras.eval_command.callback(cog, ctx, code='return 1')
            run.assert_not_awaited()
        with patch('cogs.ownerextras.EXEC_ON', True), patch('cogs.ownerextras.DevPanel', panel):
            await OwnerExtras.eval_command.callback(cog, ctx, code='return 1')
            run.assert_awaited_once_with(dev, ctx, code='return 1')
        self.assertTrue(OwnerExtras.eval_command.checks and OwnerExtras.exec_command.checks)

    async def test_exec_stays_disabled(self):
        ctx = SimpleNamespace(send=AsyncMock())
        await OwnerExtras.exec_command.callback(OwnerExtras(None), ctx, command='anything')
        self.assertIn('disabled', str(ctx.send.await_args.kwargs['view'].to_components()))

    async def test_server_list_is_private_and_reuses_existing_invite(self):
        invite = SimpleNamespace(channel=object(), url='https://discord.gg/example')
        guild = SimpleNamespace(id=1, name='Test', member_count=5, invites=AsyncMock(return_value=[invite]),
                                text_channels=[], me=object())
        ctx = SimpleNamespace(author=SimpleNamespace(send=AsyncMock()), send=AsyncMock())
        await OwnerExtras.servers.callback(OwnerExtras(SimpleNamespace(guilds=[guild])), ctx)
        self.assertEqual(ctx.author.send.await_count, 2)
        self.assertIn('discord.gg/example', str(ctx.author.send.await_args.kwargs['view'].to_components()))
        self.assertNotIn('discord.gg/example', str(ctx.send.await_args.kwargs['view'].to_components()))
