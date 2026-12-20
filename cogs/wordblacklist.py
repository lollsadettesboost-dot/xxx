"""Per-server banned words, enforced in the shared moderation flow."""
import asyncio

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import box, error, success


class WordBlacklist(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.words = {}
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS banned_words (guild_id INTEGER, word TEXT, PRIMARY KEY(guild_id,word))')
        await db.conn.commit()
        for guild_id, word in await db.fetchall('SELECT guild_id,word FROM banned_words'):
            self.words.setdefault(guild_id, set()).add(word)

    @commands.group(name='blacklist', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def blacklist(self, ctx):
        """Manage the server's banned words."""
        await ctx.send(view=error('Use `blacklist add`, `remove`, `list` or `clear`.'))

    @blacklist.command(name='add')
    @commands.has_guild_permissions(manage_guild=True)
    async def add(self, ctx, *, word: str):
        word = word.strip().casefold()
        if not word or len(word) > 200:
            return await ctx.send(view=error('Choose a word or phrase of at most 200 characters.'))
        async with self.lock:
            await db.execute('INSERT OR IGNORE INTO banned_words VALUES (?, ?)', ctx.guild.id, word)
            self.words.setdefault(ctx.guild.id, set()).add(word)
        await ctx.send(view=success('Word added to the blacklist.'))

    @blacklist.command(name='remove', aliases=['delete'])
    @commands.has_guild_permissions(manage_guild=True)
    async def remove(self, ctx, *, word: str):
        word = word.strip().casefold()
        async with self.lock:
            await db.execute('DELETE FROM banned_words WHERE guild_id=? AND word=?', ctx.guild.id, word)
            self.words.setdefault(ctx.guild.id, set()).discard(word)
        await ctx.send(view=success('Word removed from the blacklist.'))

    @blacklist.command(name='clear')
    @commands.has_guild_permissions(manage_guild=True)
    async def clear(self, ctx):
        async with self.lock:
            await db.execute('DELETE FROM banned_words WHERE guild_id=?', ctx.guild.id)
            self.words.pop(ctx.guild.id, None)
        await ctx.send(view=success('Blacklist cleared.'))

    @blacklist.command(name='list')
    @commands.has_guild_permissions(manage_guild=True)
    async def list_words(self, ctx):
        words = sorted(self.words.get(ctx.guild.id, set()))
        await ctx.send(view=box(ui.TextDisplay('### Blacklist\n' + (', '.join(discord.utils.escape_markdown(word) for word in words)[:3500] or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    async def scan(self, message):
        words = self.words.get(message.guild.id, set())
        if (message.author.guild_permissions.manage_messages or message.author.guild_permissions.manage_guild or
                not words or not any(word in (message.content or '').casefold() for word in words)):
            return False
        try:
            await message.delete()
        except discord.HTTPException:
            return False
        try:
            await message.channel.send(view=box(ui.TextDisplay(f'{message.author.mention}, your message contained a blacklisted word.')),
                                       delete_after=5, allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False))
        except discord.HTTPException:
            pass
        return True


async def setup(bot):
    await bot.add_cog(WordBlacklist(bot))
