"""Owner-granted user credit plans, independent of server premium."""
import asyncio
import time
from contextlib import asynccontextmanager

import aiosqlite
import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.ui import box, error, success

PLANS = {'basic': 3, 'pro': 6, 'ultra': 12}
DURATION = 30 * 86400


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
        self.expire_loop.start()

    async def cog_unload(self):
        task = self.expire_loop.get_task()
        self.expire_loop.cancel()
        if task:
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self.conn:
            await self.conn.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                await self.conn.execute('DELETE FROM premium_credit_plans WHERE expires<=?', (int(time.time()),))
                yield
            except BaseException:
                await self.conn.rollback()
                raise
            else:
                await self.conn.commit()

    @tasks.loop(minutes=5)
    async def expire_loop(self):
        async with self.transaction():
            pass

    async def status(self, user_id):
        async with self.transaction():
            async with self.conn.execute('SELECT plan,expires FROM premium_credit_plans WHERE user_id=?', (user_id,)) as cursor:
                plan = await cursor.fetchone()
            async with self.conn.execute('SELECT COALESCE(SUM(amount),0) FROM premium_credit_boosts WHERE user_id=?', (user_id,)) as cursor:
                used = (await cursor.fetchone())[0]
        return (plan, used)

    async def grant(self, user_id, plan):
        async with self.transaction():
            # A new plan replaces old allocations so credits cannot be spent twice.
            await self.conn.execute('DELETE FROM premium_credit_plans WHERE user_id=?', (user_id,))
            await self.conn.execute('INSERT INTO premium_credit_plans VALUES (?,?,?)', (user_id, plan, int(time.time()) + DURATION))

    async def revoke(self, user_id):
        async with self.transaction():
            await self.conn.execute('DELETE FROM premium_credit_plans WHERE user_id=?', (user_id,))

    @commands.command(name='boost')
    @commands.guild_only()
    async def boost(self, ctx):
        """Apply one internal premium credit to this server."""
        async with self.transaction():
            async with self.conn.execute('SELECT plan FROM premium_credit_plans WHERE user_id=?', (ctx.author.id,)) as cursor:
                row = await cursor.fetchone()
            async with self.conn.execute('SELECT COALESCE(SUM(amount),0) FROM premium_credit_boosts WHERE user_id=?', (ctx.author.id,)) as cursor:
                used = (await cursor.fetchone())[0]
            if not row or row[0] not in PLANS:
                result = 'No active user credit plan. Ask the bot owner for one.'
            elif used >= PLANS[row[0]]:
                result = 'All user credit boosts are already in use.'
            else:
                await self.conn.execute('INSERT INTO premium_credit_boosts VALUES (?,?,1) '
                                        'ON CONFLICT(user_id,guild_id) DO UPDATE SET amount=amount+1', (ctx.author.id, ctx.guild.id))
                result = None
        if result:
            return await ctx.send(view=error(result))
        await ctx.send(view=success('Applied one internal premium credit. This does not grant Discord boosts or server Premium.'))

    @commands.command(name='unboost', aliases=['boostremove'])
    @commands.guild_only()
    async def unboost(self, ctx):
        """Remove your internal credit boosts from this server."""
        async with self.transaction():
            async with self.conn.execute('DELETE FROM premium_credit_boosts WHERE user_id=? AND guild_id=?', (ctx.author.id, ctx.guild.id)) as cursor:
                removed = cursor.rowcount
        await ctx.send(view=success('Removed your internal credit boosts from this server.') if removed else error('You have no internal credit boosts in this server.'))

    @commands.command(name='premiumboosts')
    @commands.guild_only()
    async def premiumboosts(self, ctx):
        """Show internal credit boosts applied to this server."""
        async with self.transaction():
            async with self.conn.execute('SELECT user_id,amount FROM premium_credit_boosts WHERE guild_id=? ORDER BY amount DESC,user_id LIMIT 5', (ctx.guild.id,)) as cursor:
                leaders = await cursor.fetchall()
            async with self.conn.execute('SELECT COALESCE(SUM(amount),0) FROM premium_credit_boosts WHERE guild_id=?', (ctx.guild.id,)) as cursor:
                total = (await cursor.fetchone())[0]
        text = '\n'.join(f'<@{uid}> — {amount}' for uid, amount in leaders) or 'No internal boosts.'
        await ctx.send(view=box(ui.TextDisplay(f'### Internal Premium Credits\n**Total:** {total}\n{text}\n-# Separate from Discord boosts and server Premium.')),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(PremiumCredits())
