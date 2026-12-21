import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


class ExtensionLoadingTests(unittest.TestCase):
    def test_all_extensions_load_together_without_duplicate_commands(self):
        root = Path(__file__).resolve().parent.parent
        script = textwrap.dedent('''
            import asyncio
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import AsyncMock
            import discord
            from discord.ext import commands
            from utils import db

            async def run():
                bot = commands.Bot(command_prefix=',', intents=discord.Intents.default(), help_command=None)
                await bot._async_setup_hook()
                bot.application_info = AsyncMock(side_effect=RuntimeError('offline test'))
                await db.init()
                try:
                    for file in sorted(Path(ROOT, 'cogs').glob('*.py')):
                        if not file.name.startswith('_'):
                            await bot.load_extension(f'cogs.{file.stem}')
                    for name in ('uppercase', 'percent', 'randomword', 'lipsum', 'emojilist', 'webhooklist', 'autorespond', 'sticky', 'tag', 'reactionrole', 'starboard', 'pinmessage', 'emojiinfo', 'snowflake', 'blocks', '3d', 'balance', 'daily', 'birthday', 'note', 'notes', 'clearnotes', 'tc', 'nick', 'ar', 'rr'):
                        assert bot.get_command(name) is not None, name
                    assert bot.get_command('rr').name == 'rr'
                    assert bot.get_command('ar').name == 'ar'
                    assert bot.get_command('pin').name == 'pinterest'
                    assert bot.get_command('s').name == 'snipe'
                    assert bot.get_command('next').name == 'skip'
                    assert bot.get_command('automod config') is not None
                    for name in ('moderation', 'channel list', 'autorole off', 'logging off',
                                 'welcome off', 'goodbye off', 'pingonjoin', 'server restore',
                                 'massdmstop', 'db read', 'db readsqlite', 'db legacy', 'db importlegacy', 'db restore', 'leaveguild'):
                        assert bot.get_command(name) is not None, name
                    assert bot.get_command('dev setstatus') is None
                    assert bot.get_command('dev setgame') is None
                    from cogs.help import (_category_pages, _command_pages, _count, _example, _usage, _visible,
                                           category_view, command_categories, command_view, main_panel)
                    bot._connection.user = SimpleNamespace(display_avatar=SimpleNamespace(url='https://example.com/avatar.png'))
                    ctx = SimpleNamespace(bot=bot, prefix=',', clean_prefix=',', author=SimpleNamespace(id=1))
                    categories = command_categories(bot)
                    assert sum(_count(entries) for entries in categories.values()) == sum(
                        1 for command in bot.walk_commands() if _visible(command))
                    main_panel(ctx).to_components()
                    for category, entries in categories.items():
                        for page in range(len(_category_pages(entries))):
                            category_view(ctx, category, page).to_components()
                    for command in bot.walk_commands():
                        if _visible(command):
                            _usage(ctx, command)
                            _example(ctx, command)
                            _command_pages(command)
                    for name in ('ban', 'automod', 'config', 'help', 'db read'):
                        command_view(ctx, bot.get_command(name)).to_components()
                finally:
                    for name in list(bot.extensions)[::-1]:
                        await bot.unload_extension(name)
                    await bot.close()
                    if db.conn:
                        await db.conn.close()
            asyncio.run(run())
        ''').replace('ROOT', repr(str(root)))
        env = os.environ.copy()
        env['PYTHONPATH'] = str(root)
        env['TOPGG_WEBHOOK_PORT'] = ''
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', script], cwd=directory, env=env,
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
