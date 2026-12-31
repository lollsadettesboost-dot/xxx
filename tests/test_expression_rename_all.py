import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from cogs.expressions import Expressions


class BulkExpressionRenameTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def context(assets, *, kind='emoji'):
        author = SimpleNamespace(id=11, guild_permissions=discord.Permissions(manage_expressions=True))
        me = SimpleNamespace(guild_permissions=discord.Permissions(manage_expressions=True))
        fetch = AsyncMock(return_value=assets)
        guild = SimpleNamespace(id=1, me=me, **{f'fetch_{kind}s': fetch})
        ctx = SimpleNamespace(guild=guild, author=author, send=AsyncMock())
        interaction = SimpleNamespace(guild=guild, guild_id=guild.id, user=author,
                                      response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        return ctx, interaction, fetch

    @staticmethod
    def asset(ident, name, *, managed=False):
        return SimpleNamespace(id=ident, name=name, managed=managed, edit=AsyncMock())

    async def test_commands_are_discoverable_and_have_permission_checks(self):
        async with commands.Bot(command_prefix=',', intents=discord.Intents.none()) as bot:
            await bot.add_cog(Expressions(bot))
            for name in ('emoji rename all', 'sticker rename all', 'emoji rename', 'sticker rename'):
                command = bot.get_command(name)
                self.assertIsNotNone(command, name)
                self.assertGreaterEqual(len(command.checks), 2)

    async def test_emoji_preview_renames_existing_assets_in_place_after_confirmation(self):
        old = [self.asset(2, 'second'), self.asset(1, 'first'), self.asset(3, 'managed', managed=True)]
        ctx, interaction, fetch = self.context(old)
        cog = Expressions(None)
        await cog.emoji_rename_all.callback(cog, ctx, prefix='liability')
        for asset in old:
            asset.edit.assert_not_awaited()
        preview = ctx.send.await_args.kwargs['view']
        self.assertIn('liability01', str(preview.to_components()))
        confirm = next(item for item in preview.walk_children() if getattr(item, 'label', None) == 'Rename All')
        await confirm.callback(interaction)
        old[0].edit.assert_awaited_once_with(name='liability02', reason='Bulk emoji rename requested by 11')
        old[1].edit.assert_awaited_once_with(name='liability01', reason='Bulk emoji rename requested by 11')
        old[2].edit.assert_not_awaited()
        self.assertEqual(fetch.await_count, 2)

    async def test_sticker_confirmation_rechecks_permissions_and_skips_changed_assets(self):
        old = [self.asset(1, 'first'), self.asset(2, 'second')]
        ctx, interaction, fetch = self.context(old, kind='sticker')
        cog = Expressions(None)
        await cog.sticker_rename_all.callback(cog, ctx, prefix='New Sticker ')
        preview = ctx.send.await_args.kwargs['view']
        confirm = next(item for item in preview.walk_children() if getattr(item, 'label', None) == 'Rename All')
        ctx.author.guild_permissions.manage_expressions = False
        await confirm.callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        for asset in old:
            asset.edit.assert_not_awaited()
        ctx.author.guild_permissions.manage_expressions = True

        fetch.return_value = [old[0], self.asset(2, 'changed elsewhere')]
        await confirm.callback(interaction)
        old[0].edit.assert_awaited_once_with(name='New Sticker01', reason='Bulk sticker rename requested by 11')
        fetch.return_value[1].edit.assert_not_awaited()
        self.assertIn('**1** skipped', str(interaction.followup.send.await_args.kwargs['view'].to_components()))
