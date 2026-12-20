import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from utils.maintenance import deliver_results, execute_maintenance, maintenance_command, schedule_maintenance


class MaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        Path('data/restore-pending').mkdir(parents=True)
        Path('data/restore-pending/backup.zip').write_bytes(b'fixture')
        self.user = SimpleNamespace(id=12, send=AsyncMock())
        self.bot = SimpleNamespace(is_owner=AsyncMock(return_value=True), close=AsyncMock(),
                                   get_user=lambda uid: self.user if uid == 12 else None, fetch_user=AsyncMock())
        self.response = SimpleNamespace(send_message=AsyncMock())
        self.interaction = SimpleNamespace(user=self.user, response=self.response)

    async def asyncTearDown(self):
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_only_owner_can_schedule_one_confirmed_request(self):
        request = {'kind': 'server', 'backup': 'a1b2c3d4', 'guild_id': 42, 'user_id': 12}
        self.bot.is_owner.return_value = False
        await schedule_maintenance(self.bot, self.interaction, request)
        self.assertFalse(hasattr(self.bot, 'maintenance_request'))
        self.bot.close.assert_not_awaited()
        self.bot.is_owner.return_value = True
        await schedule_maintenance(self.bot, self.interaction, request)
        await asyncio.sleep(0)
        self.bot.close.assert_awaited_once()
        await schedule_maintenance(self.bot, self.interaction, request)
        self.bot.close.assert_awaited_once()

    async def test_command_validation_and_private_result(self):
        request = {'kind': 'database', 'backup': 'data/restore-pending/backup.zip', 'user_id': 12}
        self.assertIn('--bot-stopped', maintenance_command(request))
        Path('outside.zip').write_bytes(b'fixture')
        with self.assertRaises(ValueError):
            maintenance_command({**request, 'backup': 'outside.zip'})
        with patch('utils.maintenance.subprocess.run', return_value=SimpleNamespace(returncode=0)) as runner:
            self.assertTrue(execute_maintenance(request))
        runner.assert_called_once()
        receipt = Path('data/.maintenance-result-12.json')
        self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0o600)
        self.assertTrue(json.loads(receipt.read_text())['succeeded'])
        await deliver_results(self.bot)
        self.user.send.assert_awaited_once()
        self.assertFalse(receipt.exists())

    async def test_deferred_confirmation_reports_and_starts_maintenance(self):
        request = {'kind': 'database', 'backup': 'data/restore-pending/backup.zip', 'user_id': 12}
        self.interaction.followup = SimpleNamespace(send=AsyncMock())
        await schedule_maintenance(self.bot, self.interaction, request, deferred=True)
        await asyncio.sleep(0)
        self.interaction.followup.send.assert_awaited_once()
        self.response.send_message.assert_not_awaited()
        self.bot.close.assert_awaited_once()

    async def test_failure_result_reports_partial_server_risk(self):
        request = {'kind': 'server', 'backup': 'a1b2c3d4', 'guild_id': 42, 'user_id': 12}
        with patch('utils.maintenance.subprocess.run', return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(execute_maintenance(request))
        await deliver_results(self.bot)
        self.assertIn('partially restored', self.user.send.await_args.args[0])

    async def test_partial_legacy_result_is_reported_as_partial(self):
        Path('data/legacy-pending').mkdir()
        Path('data/legacy-pending/export.json').write_text('{}')
        request = {'kind': 'legacy', 'backup': 'data/legacy-pending/export.json', 'user_id': 12,
                   'partial': True, 'overwrite': True}
        with patch('utils.maintenance.subprocess.run', return_value=SimpleNamespace(returncode=0)):
            self.assertTrue(execute_maintenance(request))
        await deliver_results(self.bot)
        self.assertIn('Partial import', self.user.send.await_args.args[0])
        self.assertIn('Unsupported', self.user.send.await_args.args[0])
