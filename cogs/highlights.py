"""Private, permission-aware keyword notifications."""
import asyncio
import time

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import box, error, success


class Highlights(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.words = {}
        self.last_sent = {}
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS highlights (user_id INTEGER, word TEXT, PRIMARY KEY(user_id,word))')
        await db.conn.commit()
        for user, word in await db.fetchall('SELECT user_id,word FROM highlights'):
            self.words.setdefault(user, set()).add(word)

    @commands.group(name='highlight', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def highlight(self, ctx):
        """Manage words that send you private notifications."""
        await ctx.send(view=error('Use `highlight add`, `remove`, `list` or `clear`.'))

    @highlight.command(name='add')
    @commands.guild_only()
    async def highlight_add(self, ctx, *, word: str):
        word = word.strip().casefold()
        if not word or len(word) > 200:
            return await ctx.send(view=error('Choose a word or phrase of at most 200 characters.'))
        async with self.lock:
            await db.execute('INSERT OR IGNORE INTO highlights VALUES (?, ?)', ctx.author.id, word)
            self.words.setdefault(ctx.author.id, set()).add(word)
        await ctx.send(view=success('Highlight saved.'))

    @highlight.command(name='remove', aliases=['delete'])
    @commands.guild_only()
    async def highlight_remove(self, ctx, *, word: str):
        word = word.strip().casefold()
        async with self.lock:
            await db.execute('DELETE FROM highlights WHERE user_id=? AND word=?', ctx.author.id, word)
            self.words.setdefault(ctx.author.id, set()).discard(word)
        await ctx.send(view=success('Highlight removed.'))

    @highlight.command(name='clear')
    @commands.guild_only()
    async def highlight_clear(self, ctx):
        async with self.lock:
            await db.execute('DELETE FROM highlights WHERE user_id=?', ctx.author.id)
            self.words.pop(ctx.author.id, None)
        await ctx.send(view=success('Highlights cleared.'))

    @highlight.command(name='list')
    @commands.guild_only()
    async def highlight_list(self, ctx):
        words = sorted(self.words.get(ctx.author.id, set()))
        await ctx.send(view=box(ui.TextDisplay('### Highlights\n' + (', '.join(discord.utils.escape_markdown(word) for word in words)[:3500] or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    async def on_message(self, message):
        if not message.content or not self.words:
            return
        if (await self.bot.get_context(message)).prefix:
            return
        text = message.content.casefold()
        now = time.monotonic()
        for user_id, words in tuple(self.words.items()):
            if user_id == message.author.id or not any(word in text for word in words):
                continue
            member = message.guild.get_member(user_id)
            if not member or member.bot:
                continue
            permissions = message.channel.permissions_for(member)
            if not permissions.view_channel or not permissions.read_message_history:
                continue
            key = (message.guild.id, user_id)
            if now - self.last_sent.get(key, float('-inf')) < 30:
                continue
            self.last_sent[key] = now
            name = discord.utils.escape_markdown(message.guild.name)
            excerpt = '' if getattr(message.channel, 'is_nsfw', lambda: False)() else '\n' + discord.utils.escape_markdown(message.content[:500])
            try:
                await member.send(f'Highlight in **{name}**: {message.jump_url}{excerpt}', allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass


async def setup(bot):
    await bot.add_cog(Highlights(bot))
