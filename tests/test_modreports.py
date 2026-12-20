import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.modreports import ModReports


class ModReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_only_confirms_after_successful_delivery(self):
        channel = SimpleNamespace(send=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, get_channel=lambda _: channel),
                              channel=SimpleNamespace(mention='<#2>'), author=SimpleNamespace(id=3), send=AsyncMock())
        user = SimpleNamespace(id=4)
        with patch('cogs.modreports.db.fetchone', AsyncMock(return_value=(5,))):
            await ModReports.modreport.callback(ModReports(None), ctx, user, reason='reason')
        channel.send.assert_awaited_once()
        ctx.send.assert_awaited_once()
        self.assertFalse(channel.send.await_args.kwargs['allowed_mentions'].everyone)

    async def test_missing_destination_does_not_send_report(self):
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, get_channel=lambda _: None), send=AsyncMock())
        with patch('cogs.modreports.db.fetchone', AsyncMock(return_value=None)):
            await ModReports.modreport.callback(ModReports(None), ctx, SimpleNamespace(id=4), reason='reason')
        ctx.send.assert_awaited_once()
