import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from cogs.community import Community
from cogs.boosterroles import BoosterRoles
from cogs.liveleaderboard import LiveLeaderboard
from cogs.moderation import Moderation
from cogs.security import Security
from cogs.securitylimits import SecurityLimits
from cogs.voicemaster import VoiceMaster
from utils import db
from utils.checks import NotAntinukeAdmin


class FreeAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.bot = commands.Bot(command_prefix=',', intents=discord.Intents.none(), help_command=None)
        await self.bot._async_setup_hook()
        for cog in (Security(self.bot), SecurityLimits(), Community(self.bot), VoiceMaster(self.bot), LiveLeaderboard(self.bot), BoosterRoles(self.bot)):
            await self.bot.add_cog(cog)
        self.author = SimpleNamespace(id=2, guild_permissions=discord.Permissions.all())
        self.ctx = SimpleNamespace(bot=self.bot, command=None, guild=SimpleNamespace(id=1, owner_id=2),
                                   author=self.author, permissions=discord.Permissions.all(), bot_permissions=discord.Permissions.all(),
                                   me=SimpleNamespace(guild_permissions=discord.Permissions.all()))

    async def asyncTearDown(self):
        await self.bot.close()
        if db.conn:
            await db.conn.close()
            db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_all_previously_premium_commands_allow_eligible_users_without_a_plan(self):
        names = ('staff apply', 'antinuke enable', 'antinuke disable', 'antinuke config', 'antinuke punishment',
                 'antinuke threshold', 'antinuke module', 'antinuke modules', 'antinuke recovery', 'antinuke status',
                 'antinuke reset', 'setlimit', 'setpunishment', 'antilimit', 'jointocreate', 'voicemaster setup',
                 'voicemaster config', 'voicemaster reset', 'liveleaderboard setup', 'liveleaderboard reset')
        flags = {'ANTINUKE_PREMIUM': 'true', 'STAFF_APPLY_PREMIUM': 'true', 'VOICEMASTER_PREMIUM': 'true', 'LIVELB_PREMIUM': 'true'}
        self.assertIsNone(await db.fetchone('SELECT 1 FROM premium WHERE guild_id=?', 1))
        with patch.dict(os.environ, flags):
            for name in names:
                command = self.bot.get_command(name)
                self.assertIsNotNone(command, name)
                self.assertTrue(await command.can_run(self.ctx), name)

    async def test_admin_checks_are_still_enforced(self):
        self.author.id = 3
        self.ctx.permissions = discord.Permissions.none()
        with self.assertRaises(NotAntinukeAdmin):
            await self.bot.get_command('antinuke enable').can_run(self.ctx)
        with self.assertRaises(commands.MissingPermissions):
            await self.bot.get_command('voicemaster setup').can_run(self.ctx)
        with self.assertRaises(commands.MissingPermissions):
            await self.bot.get_command('liveleaderboard setup').can_run(self.ctx)
        self.assertTrue(await self.bot.get_command('staff apply').can_run(self.ctx))
        self.author.guild_permissions = discord.Permissions.none()
        self.author.premium_since = None
        self.assertTrue(await self.bot.get_command('boosterrole create').can_run(self.ctx))

    async def test_role_icon_is_not_blocked_by_a_local_boost_check(self):
        attachment = SimpleNamespace(read=AsyncMock(return_value=b'icon'))
        role = SimpleNamespace(mention='<@&4>', edit=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(features=[]), author=self.author,
                              message=SimpleNamespace(attachments=[attachment]), send=AsyncMock())
        await Moderation.roleicon.callback(Moderation(None), ctx, role)
        role.edit.assert_awaited_once()
        role.edit.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no')
        await Moderation.roleicon.callback(Moderation(None), ctx, role)
        self.assertIn('Discord did not accept', str(ctx.send.await_args.kwargs['view'].to_components()))


if __name__ == '__main__':
    unittest.main()
