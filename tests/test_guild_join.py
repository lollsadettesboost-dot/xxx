import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.events import Events


class GuildJoinTests(unittest.IsolatedAsyncioTestCase):
    def test_old_variable_does_not_break_extension_loading(self):
        env = dict(os.environ, MIN_GUILD_MEMBERS='not-a-number')
        result = subprocess.run([sys.executable, '-c', 'import cogs.events'], env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_small_servers_receive_normal_onboarding_and_bot_stays(self):
        for count in (1, 30, 31, None):
            for welcomed in (False, True):
                with self.subTest(count=count, welcomed=welcomed):
                    owner = SimpleNamespace(send=AsyncMock())

                    async def audit_logs(**kwargs):
                        if False:
                            yield

                    guild = SimpleNamespace(id=1, owner_id=2, owner=owner, name='Test',
                                            member_count=count, audit_logs=audit_logs, leave=AsyncMock())
                    onboarding = SimpleNamespace(send_welcome=AsyncMock(return_value=welcomed))
                    bot = SimpleNamespace(user=SimpleNamespace(id=3, name='liability'),
                                          get_cog=lambda _: onboarding)
                    # Previously configured Railway variables must not reinstate the limit.
                    with patch.dict(os.environ, {'MIN_GUILD_MEMBERS': '30'}):
                        await Events(bot).on_guild_join(guild)
                    guild.leave.assert_not_awaited()
                    onboarding.send_welcome.assert_awaited_once_with(guild)
                    self.assertEqual(owner.send.await_count, 0 if welcomed else 1)

