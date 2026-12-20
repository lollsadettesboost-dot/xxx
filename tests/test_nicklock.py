import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.nicklock import NickLock


class NickLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_enforces_current_lock_when_nickname_changes(self):
        cog = NickLock(None)
        guild = SimpleNamespace(id=3, owner_id=9, me=SimpleNamespace(top_role=10, guild_permissions=SimpleNamespace(manage_nicknames=True)))
        after = SimpleNamespace(id=4, guild=guild, nick='new', top_role=1, edit=AsyncMock())
        with patch('cogs.nicklock.db.fetchone', AsyncMock(return_value=('locked',))):
            await cog.on_member_update(SimpleNamespace(nick='old'), after)
        after.edit.assert_awaited_once_with(nick='locked', reason='Enforcing locked nickname')

    async def test_removed_lock_does_not_enforce_stale_event(self):
        cog = NickLock(None)
        after = SimpleNamespace(id=4, guild=SimpleNamespace(id=3), nick='new', edit=AsyncMock())
        with patch('cogs.nicklock.db.fetchone', AsyncMock(return_value=None)):
            await cog.on_member_update(SimpleNamespace(nick='old'), after)
        after.edit.assert_not_awaited()

    async def test_same_nickname_does_not_query_or_edit(self):
        cog = NickLock(None)
        after = SimpleNamespace(nick='same', edit=AsyncMock())
        with patch('cogs.nicklock.db.fetchone', AsyncMock()) as fetch:
            await cog.on_member_update(SimpleNamespace(nick='same'), after)
        fetch.assert_not_awaited()
        after.edit.assert_not_awaited()
