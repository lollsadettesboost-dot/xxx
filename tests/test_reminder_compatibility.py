import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.misc import Misc


class ReminderCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_remind_and_existing_list_dispatch(self):
        cog = SimpleNamespace(reminder_add=AsyncMock(), reminder_list=AsyncMock())
        ctx = SimpleNamespace()
        await Misc.reminder.callback(cog, ctx, '30m', text='Take a break')
        cog.reminder_add.assert_awaited_once_with(ctx, '30m', text='Take a break')
        await Misc.reminder.callback(cog, ctx)
        await Misc.reminders.callback(cog, ctx)
        self.assertEqual(cog.reminder_list.await_count, 2)
