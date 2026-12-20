"""Stored permission labels from the source; never Discord privileges."""
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success


class FakePermissions(commands.Cog):
    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS fake_permission_labels (guild_id INTEGER, role_id INTEGER, label TEXT, PRIMARY KEY(guild_id,role_id,label))')
        await db.conn.commit()

    @commands.group(name='fakepermissions', aliases=['fakeperms', 'fakeperm'], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def fakepermissions(self, ctx):
        """Manage stored labels that do not grant Discord or bot permissions."""
        await self.show(ctx, None)

    async def show(self, ctx, role):
        if role:
            rows = await db.fetchall('SELECT role_id,label FROM fake_permission_labels WHERE guild_id=? AND role_id=? ORDER BY role_id,label', ctx.guild.id, role.id)
        else:
            rows = await db.fetchall('SELECT role_id,label FROM fake_permission_labels WHERE guild_id=? ORDER BY role_id,label', ctx.guild.id)
        lines = [f'<@&{rid}> — {discord.utils.escape_markdown(label)}' for rid, label in rows[:50]]
        text = '### Fake Permission Labels\n' + ('\n'.join(lines)[:3000] or 'None.')
        text += '\n-# These labels do not grant Discord permissions or bypass bot checks.'
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @fakepermissions.command(name='list')
    @commands.has_guild_permissions(administrator=True)
    async def list_labels(self, ctx, role: discord.Role = None):
        await self.show(ctx, role)

    @fakepermissions.command(name='add')
    @commands.has_guild_permissions(administrator=True)
    async def add(self, ctx, role: discord.Role, *, label: str):
        label = label.strip()
        if not label or len(label) > 100:
            return await ctx.send(view=error('Choose a label of 1–100 characters.'))
        await db.execute('INSERT OR IGNORE INTO fake_permission_labels VALUES (?, ?, ?)', ctx.guild.id, role.id, label)
        await ctx.send(view=success('Label saved. It does not grant any permissions.'))

    @fakepermissions.command(name='remove')
    @commands.has_guild_permissions(administrator=True)
    async def remove(self, ctx, role: discord.Role, *, label: str):
        await db.execute('DELETE FROM fake_permission_labels WHERE guild_id=? AND role_id=? AND label=?', ctx.guild.id, role.id, label.strip())
        await ctx.send(view=success('Label removed.'))


async def setup(bot):
    await bot.add_cog(FakePermissions())
