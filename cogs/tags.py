"""Server tags for reusable responses."""
import re

import discord
from discord import ui
from discord.ext import commands

from cogs.help import show_usage
from utils import db
from utils.ui import box, error, success


class Tags(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS custom_tags (
            guild_id INTEGER NOT NULL, name TEXT NOT NULL, content TEXT NOT NULL, author_id INTEGER NOT NULL,
            PRIMARY KEY (guild_id, name))''')
        await db.conn.commit()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    @commands.group(name='tag', invoke_without_command=True, case_insensitive=True,
                    extras={'perm': 'None', 'usage': 'tag <name>'})
    async def tag(self, ctx, *, name: str = None):
        """Show a server tag."""
        if not name:
            return await show_usage(ctx)
        row = await db.fetchone('SELECT content FROM custom_tags WHERE guild_id=? AND name=?', ctx.guild.id, name.strip().lower())
        if not row:
            return await ctx.send(view=error('Tag not found.'))
        content = row[0].replace('{user}', ctx.author.mention)
        await ctx.send(view=box(ui.TextDisplay(content[:3500])), allowed_mentions=discord.AllowedMentions.none())

    @tag.command(name='add', aliases=['create'], extras={'perm': 'Manage Messages', 'usage': 'tag add <name> <content>'})
    @commands.has_permissions(manage_messages=True)
    async def tag_add(self, ctx, name: str, *, content: str):
        """Create or replace a server tag."""
        name = name.lower()
        if not re.fullmatch(r'[a-z0-9_-]{1,64}', name) or not content.strip() or len(content) > 1900:
            return await show_usage(ctx)
        await db.execute('INSERT OR REPLACE INTO custom_tags VALUES (?, ?, ?, ?)', ctx.guild.id, name, content, ctx.author.id)
        await ctx.send(view=success(f'Tag `{name}` saved.'))

    @tag.command(name='remove', aliases=['delete'], extras={'perm': 'Manage Messages', 'usage': 'tag remove <name>'})
    @commands.has_permissions(manage_messages=True)
    async def tag_remove(self, ctx, name: str):
        """Remove a server tag."""
        name = name.lower()
        if not await db.fetchone('SELECT 1 FROM custom_tags WHERE guild_id=? AND name=?', ctx.guild.id, name):
            return await ctx.send(view=error('Tag not found.'))
        await db.execute('DELETE FROM custom_tags WHERE guild_id=? AND name=?', ctx.guild.id, name)
        await ctx.send(view=success(f'Tag `{name}` removed.'))

    @tag.command(name='edit', extras={'perm': 'Manage Messages', 'usage': 'tag edit <name> <content>'})
    @commands.has_permissions(manage_messages=True)
    async def tag_edit(self, ctx, name: str, *, content: str):
        """Update a server tag."""
        name = name.lower()
        if not content.strip() or len(content) > 1900:
            return await show_usage(ctx)
        if not await db.fetchone('SELECT 1 FROM custom_tags WHERE guild_id=? AND name=?', ctx.guild.id, name):
            return await ctx.send(view=error('Tag not found.'))
        await db.execute('UPDATE custom_tags SET content=? WHERE guild_id=? AND name=?', content, ctx.guild.id, name)
        await ctx.send(view=success(f'Tag `{name}` updated.'))

    @tag.command(name='info', extras={'perm': 'None', 'usage': 'tag info <name>'})
    async def tag_info(self, ctx, name: str):
        """Show a tag's content and creator."""
        row = await db.fetchone('SELECT content, author_id FROM custom_tags WHERE guild_id=? AND name=?', ctx.guild.id, name.lower())
        if not row:
            return await ctx.send(view=error('Tag not found.'))
        await ctx.send(view=box(ui.TextDisplay(f'### Tag: {name}\n{row[0]}\n-# Created by <@{row[1]}>')), allowed_mentions=discord.AllowedMentions.none())

    @tag.command(name='list', extras={'perm': 'None'})
    async def tag_list(self, ctx):
        """List server tags."""
        rows = await db.fetchall('SELECT name FROM custom_tags WHERE guild_id=? ORDER BY name', ctx.guild.id)
        names = ', '.join(f'`{row[0]}`' for row in rows)
        await ctx.send(view=box(ui.TextDisplay('### Tags\n' + (names[:3500] or 'No tags configured.'))))


async def setup(bot):
    await bot.add_cog(Tags(bot))
