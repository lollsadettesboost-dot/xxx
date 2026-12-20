"""Personal biography and private diary commands."""
import datetime
import io
import time

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success


class Personal(commands.Cog):
    async def cog_load(self):
        # The profile table is also used by the existing profile editor.
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS profiles (user_id INTEGER PRIMARY KEY, bio TEXT, color TEXT);
            CREATE TABLE IF NOT EXISTS diaries (id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL, content TEXT NOT NULL, created INTEGER NOT NULL);
        ''')
        await db.conn.commit()

    @commands.group(name='bio', invoke_without_command=True, case_insensitive=True, extras={'usage': 'bio [user]'})
    async def bio(self, ctx, user: discord.User = None):
        """Show a user's profile biography."""
        user = user or ctx.author
        row = await db.fetchone('SELECT bio FROM profiles WHERE user_id=?', user.id)
        value = row[0] if row and row[0] else '*No bio set.*'
        await ctx.send(view=box(ui.TextDisplay(f'### {discord.utils.escape_markdown(user.display_name)}’s Bio\n{value}')),
                       allowed_mentions=discord.AllowedMentions.none())

    @bio.command(name='set', extras={'usage': 'bio set <text>'})
    async def bio_set(self, ctx, *, text: str):
        """Update your profile biography."""
        if not text.strip() or len(text) > 200:
            return await ctx.send(view=error('Enter a biography of at most 200 characters.'))
        await db.execute('''INSERT INTO profiles (user_id, bio) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET bio=excluded.bio''', ctx.author.id, text)
        await ctx.send(view=success('Bio updated.'))

    @commands.group(name='diary', invoke_without_command=True, case_insensitive=True)
    async def diary(self, ctx):
        """Send your diary entries privately."""
        await self.send_diary(ctx)

    @diary.command(name='write', extras={'usage': 'diary write <text>'})
    async def diary_write(self, ctx, *, text: str):
        """Save a diary entry."""
        if not text.strip() or len(text) > 1900:
            return await ctx.send(view=error('Enter an entry of at most 1,900 characters.'))
        await db.execute('INSERT INTO diaries (user_id, content, created) VALUES (?, ?, ?)', ctx.author.id, text, int(time.time()))
        await db.execute('DELETE FROM diaries WHERE user_id=? AND id NOT IN (SELECT id FROM diaries WHERE user_id=? ORDER BY id DESC LIMIT 20)', ctx.author.id, ctx.author.id)
        await ctx.send(view=success('Diary entry saved. Use `diary read` to see it privately.'))

    async def send_diary(self, ctx):
        rows = await db.fetchall('SELECT content, created FROM diaries WHERE user_id=? ORDER BY id', ctx.author.id)
        if not rows:
            return await ctx.send(view=error('Your diary is empty.'))
        text = '\n\n'.join(f'{datetime.datetime.fromtimestamp(created, datetime.timezone.utc):%Y-%m-%d}: {content}' for content, created in rows)
        try:
            if len(text) <= 3500:
                await ctx.author.send(view=box(ui.TextDisplay(f'### Your Diary\n{text}')), allowed_mentions=discord.AllowedMentions.none())
            else:
                await ctx.author.send('Your diary is attached.', file=discord.File(io.BytesIO(text.encode()), filename='diary.txt'),
                                      allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send you a DM.'))
        if ctx.guild:
            await ctx.send(view=success('Sent your diary by DM.'))

    @diary.command(name='read')
    async def diary_read(self, ctx):
        """Read your diary in a direct message."""
        await self.send_diary(ctx)


async def setup(bot):
    await bot.add_cog(Personal())
