import datetime
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from cogs.serverstats import ServerStats, day
from utils import db, statscard


class StatsCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.temp = tempfile.TemporaryDirectory()
        os.chdir(self.temp.name)
        await db.init()
        await db.conn.executescript('''
        CREATE TABLE st_msg (guild_id INTEGER, day TEXT, user_id INTEGER, channel_id INTEGER, n INTEGER);
        CREATE TABLE st_mem (guild_id INTEGER, day TEXT, joins INTEGER, leaves INTEGER);
        CREATE TABLE st_voice (guild_id INTEGER, day TEXT, user_id INTEGER, secs INTEGER);
        ''')
        await db.conn.commit()

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.release_use_lock()
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.temp.cleanup()

    async def test_periods_use_distinct_real_counts_and_render(self):
        for offset, amount in ((0, 10), (3, 20), (12, 30), (40, 40)):
            await db.execute('INSERT INTO st_msg VALUES (?,?,?,?,?)', 1, day(offset), 2, 3, amount)
        avatar = SimpleNamespace(replace=lambda **kwargs: SimpleNamespace(url='https://example.com/avatar.png'))
        cog = ServerStats(SimpleNamespace(user=SimpleNamespace(name='liability', display_avatar=avatar)))
        cog.flush = AsyncMock()
        guild = SimpleNamespace(id=1, name='Example', icon=None, member_count=10,
                                created_at=datetime.datetime(2020, 1, 1),
                                get_member=lambda _: None, get_channel=lambda _: None)
        with patch('cogs.serverstats._avatar', AsyncMock(return_value=None)):
            values = await cog.collect(guild, '1M')
        self.assertEqual(values['period_counts'], {1: 10, 7: 30, 30: 60})
        self.assertEqual(values['msgs'], 60)
        self.assertEqual(values['msgs_total'], 100)
        rows = []
        original = statscard._stat_row
        def observe(*args, **kwargs):
            rows.append(args[4:7])
            return original(*args, **kwargs)
        with patch('utils.statscard._stat_row', side_effect=observe):
            image = statscard.render('messages', values)
        self.assertEqual(Image.open(image).format, 'PNG')
        self.assertEqual(rows[:6], [('1D', '10', 'messages'), ('1D', '10', '/ day'),
                                    ('7D', '30', 'messages'), ('7D', '4.3', '/ day'),
                                    ('30D', '60', 'messages'), ('30D', '2', '/ day')])

    async def test_period_argument_preserves_selection_and_rejects_invalid(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=1), send=AsyncMock(), typing=MagicMock())
        ctx.typing.return_value.__aenter__ = AsyncMock()
        ctx.typing.return_value.__aexit__ = AsyncMock()
        state = MagicMock()
        state.image = AsyncMock(return_value=('stats.png', object()))
        state.caption.return_value = '-# Example · message analytics'
        with patch('cogs.serverstats.StatsView', return_value=state) as factory:
            await ServerStats.stats.callback(ServerStats(None), ctx, '7d')
        self.assertEqual(factory.call_args.args[2], '7D')
        self.assertEqual(ctx.send.await_args.kwargs['content'], '-# Example · message analytics')
        await ServerStats.stats.callback(ServerStats(None), ctx, 'invalid')
        self.assertIn('Choose a period', str(ctx.send.await_args.kwargs['view'].to_components()))
