"""Free internal boosts, independent of Discord server boosts."""
import asyncio
from contextlib import asynccontextmanager

import aiosqlite
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success

FREE_PLAN_EXPIRY = 2**62


class PremiumCredits(commands.Cog):
    def __init__(self):
        self.conn = None
        self.lock = asyncio.Lock()

    async def cog_load(self):
        self.conn = await aiosqlite.connect(db.DB_PATH)
        await self.conn.execute('PRAGMA foreign_keys=ON')
        await self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS premium_credit_plans (user_id INTEGER PRIMARY KEY, plan TEXT NOT NULL, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS premium_credit_boosts (user_id INTEGER NOT NULL REFERENCES premium_credit_plans(user_id) ON DELETE CASCADE,
            guild_id INTEGER NOT NULL, amount INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,guild_id));
        ''')
        await self.conn.commit()

    async def cog_unload(self):
        if self.conn:
            await self.conn.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                yield
            except BaseException:
                await self.conn.rollback()
                raise
            else:
                await self.conn.commit()

    @commands.command(name='boost')
    @commands.guild_only()
    async def boost(self, ctx):
        """Add a free internal boost to this server."""
        async with self.transaction():
            # Keep the existing schema and allocations usable without a paid plan.
            await self.conn.execute('INSERT OR IGNORE INTO premium_credit_plans (user_id,plan,expires) VALUES (?,?,?)',
                                    (ctx.author.id, 'free', FREE_PLAN_EXPIRY))
            await self.conn.execute('INSERT INTO premium_credit_boosts VALUES (?,?,1) '
                                    'ON CONFLICT(user_id,guild_id) DO UPDATE SET amount=amount+1', (ctx.author.id, ctx.guild.id))
        await ctx.send(view=success('Added one free internal boost. This does not add a Discord server boost.'))

    @commands.command(name='unboost', aliases=['boostremove'])
    @commands.guild_only()
    async def unboost(self, ctx):
        """Remove your internal boosts from this server."""
        async with self.transaction():
            async with self.conn.execute('DELETE FROM premium_credit_boosts WHERE user_id=? AND guild_id=?', (ctx.author.id, ctx.guild.id)) as cursor:
                removed = cursor.rowcount
        await ctx.send(view=success('Removed your internal boosts from this server.') if removed else error('You have no internal boosts in this server.'))

    @commands.command(name='premiumboosts')
    @commands.guild_only()
    async def premiumboosts(self, ctx):
        """Show free internal boosts applied to this server."""
        async with self.transaction():
            async with self.conn.execute('SELECT user_id,amount FROM premium_credit_boosts WHERE guild_id=? ORDER BY amount DESC,user_id LIMIT 5', (ctx.guild.id,)) as cursor:
                leaders = await cursor.fetchall()
            async with self.conn.execute('SELECT COALESCE(SUM(amount),0) FROM premium_credit_boosts WHERE guild_id=?', (ctx.guild.id,)) as cursor:
                total = (await cursor.fetchone())[0]
        text = '\n'.join(f'<@{uid}> — {amount}' for uid, amount in leaders) or 'No internal boosts.'
        await ctx.send(view=box(ui.TextDisplay(f'### Internal Boosts\n**Total:** {total}\n{text}\n-# These are free and separate from Discord server boosts.')),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(PremiumCredits())
