"""Private moderation notes scoped to each server."""
import io
import time

import discord
from discord.ext import commands

from utils import db
from utils.ui import error, success


class ModNotes(commands.Cog):
    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS moderator_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            moderator_id INTEGER NOT NULL, content TEXT NOT NULL, created INTEGER NOT NULL)''')
        await db.conn.commit()

    @commands.command(name='note', extras={'perm': 'Moderate Members', 'usage': 'note <user> <text>'})
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def note(self, ctx, user: discord.User, *, text: str):
        """Add a private moderation note for a user."""
        if not text.strip() or len(text) > 1900:
            return await ctx.send(view=error('Please provide a note of at most 1,900 characters.'))
        await db.execute('INSERT INTO moderator_notes (guild_id, user_id, moderator_id, content, created) VALUES (?, ?, ?, ?, ?)',
                         ctx.guild.id, user.id, ctx.author.id, text, int(time.time()))
        await ctx.send(view=success(f'Note added for **{discord.utils.escape_markdown(user.display_name)}**.'))

    @commands.command(name='notes', extras={'perm': 'Moderate Members', 'usage': 'notes <user>'})
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def notes(self, ctx, user: discord.User):
        """Send a user's moderation notes privately."""
        rows = await db.fetchall('SELECT content, moderator_id, created FROM moderator_notes WHERE guild_id=? AND user_id=? ORDER BY id', ctx.guild.id, user.id)
        if not rows:
            return await ctx.send(view=error('No notes for that user.'))
        text = '\n\n'.join(f'{n}. {content}\n— Moderator {moderator}, <t:{created}:d>'
                           for n, (content, moderator, created) in enumerate(rows, 1))
        try:
            await ctx.author.send(content='Your requested moderation notes are attached.',
                                  file=discord.File(io.BytesIO(text.encode('utf-8')), filename='moderation-notes.txt'),
                                  allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send you a DM.'))
        await ctx.send(view=success('Notes sent by DM.'))

    @commands.command(name='clearnotes', extras={'perm': 'Administrator', 'usage': 'clearnotes <user>'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def clearnotes(self, ctx, user: discord.User):
        """Remove all moderation notes for a user in this server."""
        await db.execute('DELETE FROM moderator_notes WHERE guild_id=? AND user_id=?', ctx.guild.id, user.id)
        await ctx.send(view=success(f'Notes cleared for **{discord.utils.escape_markdown(user.display_name)}**.'))


async def setup(bot):
    await bot.add_cog(ModNotes())
