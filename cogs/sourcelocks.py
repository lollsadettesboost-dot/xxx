"""Optional per-server text echo effects."""
import asyncio
import random
import re

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import box, success

WORDS = ('skibidi', 'rizz', 'gyatt', 'fanum tax', 'sigma', 'no cap', 'bussin', 'ohio', 'mewing', 'sussy')


class SourceLocks(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.enabled = set()
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS text_echo_locks (guild_id INTEGER, user_id INTEGER, kind TEXT, PRIMARY KEY(guild_id,user_id,kind))')
        await db.conn.commit()
        self.enabled = set(await db.fetchall('SELECT guild_id,user_id,kind FROM text_echo_locks'))

    async def toggle(self, ctx, user, kind):
        key = (ctx.guild.id, user.id, kind)
        async with self.lock:
            enabled = key not in self.enabled
            if enabled:
                await db.execute('INSERT OR IGNORE INTO text_echo_locks VALUES (?, ?, ?)', *key)
                self.enabled.add(key)
            else:
                await db.execute('DELETE FROM text_echo_locks WHERE guild_id=? AND user_id=? AND kind=?', *key)
                self.enabled.discard(key)
        await ctx.send(view=success(f'{kind.title()} echo **{"enabled" if enabled else "disabled"}**.'))

    @commands.command(name='brainrotlock')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def brainrotlock(self, ctx, user: discord.Member):
        """Toggle a playful text echo for a member in this server."""
        await self.toggle(ctx, user, 'brainrot')

    @commands.command(name='uwulock')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def uwulock(self, ctx, user: discord.Member):
        """Toggle an uwu text echo for a member in this server."""
        await self.toggle(ctx, user, 'uwu')

    async def on_message(self, message):
        key = (message.guild.id, message.author.id)
        brainrot = (*key, 'brainrot') in self.enabled
        uwu = (*key, 'uwu') in self.enabled
        if not (brainrot or uwu) or not message.content:
            return
        if (await self.bot.get_context(message)).prefix:
            return
        if brainrot:
            text = ' '.join(f'{word} {random.choice(WORDS)}' if random.random() < .35 else word for word in message.content.split()) + ' 💀'
        else:
            text = re.sub('[rlRL]', lambda match: 'W' if match[0].isupper() else 'w', message.content) + ' uwu'
        try:
            await message.channel.send(view=box(ui.TextDisplay('> ' + text[:1800])), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass


async def setup(bot):
    await bot.add_cog(SourceLocks(bot))
