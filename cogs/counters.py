"""Named channel counters that track server membership."""
import asyncio

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success


class Counters(commands.Cog):
    def __init__(self):
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS channel_counters (
            guild_id INTEGER NOT NULL, name TEXT NOT NULL COLLATE NOCASE, channel_id INTEGER NOT NULL, kind TEXT NOT NULL,
            value INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (guild_id, name))''')
        await db.conn.commit()

    @commands.group(name='counter', invoke_without_command=True, case_insensitive=True,
                    extras={'perm': 'Manage Channels', 'usage': 'counter <create|delete|list>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    async def counter(self, ctx):
        """Manage channel counters."""
        await ctx.send(view=box(ui.TextDisplay('Use `counter create`, `counter delete` or `counter list`.')))

    @counter.command(name='create', extras={'perm': 'Manage Channels', 'usage': 'counter create <name> <channel> [members|bots|all|custom]'})
    @commands.has_guild_permissions(manage_channels=True)
    async def counter_create(self, ctx, name: str, channel: discord.abc.GuildChannel, kind: str = 'custom'):
        """Create a named counter in an existing channel."""
        kind = kind.lower()
        if kind not in ('members', 'bots', 'all', 'custom') or len(name) > 80:
            return await ctx.send(view=error('Choose members, bots, all or custom and a name of at most 80 characters.'))
        if not channel.permissions_for(ctx.author).manage_channels or not channel.permissions_for(ctx.guild.me).manage_channels:
            return await ctx.send(view=error('Manage Channels is required in that channel.'))
        if kind == 'bots' and not ctx.guild.chunked:
            try:
                await ctx.guild.chunk(cache=True)
            except (discord.DiscordException, asyncio.TimeoutError):
                return await ctx.send(view=error('I could not load the member list.'))
        count = (ctx.guild.member_count or 0) if kind in ('members', 'all') else sum(m.bot for m in ctx.guild.members) if kind == 'bots' else 0
        try:
            await channel.edit(name=f'{name}: {count}'[:100], reason=f'Counter requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not rename that channel.'))
        async with self.lock:
            await db.execute('INSERT OR REPLACE INTO channel_counters VALUES (?, ?, ?, ?, ?)', ctx.guild.id, name, channel.id, kind, count)
        await ctx.send(view=success(f'Counter **{discord.utils.escape_markdown(name)}** created in {channel.mention}.'))

    @counter.command(name='delete', aliases=['remove'], extras={'perm': 'Manage Channels', 'usage': 'counter delete <name>'})
    @commands.has_guild_permissions(manage_channels=True)
    async def counter_delete(self, ctx, name: str):
        """Remove a counter without deleting its channel."""
        async with self.lock:
            row = await db.fetchone('SELECT 1 FROM channel_counters WHERE guild_id=? AND name=?', ctx.guild.id, name.lower())
            if row:
                await db.execute('DELETE FROM channel_counters WHERE guild_id=? AND name=?', ctx.guild.id, name.lower())
        await ctx.send(view=success('Counter removed.') if row else error('Counter not found.'))

    @counter.command(name='list', extras={'perm': 'Manage Channels'})
    @commands.has_guild_permissions(manage_channels=True)
    async def counter_list(self, ctx):
        """List server counters."""
        rows = await db.fetchall('SELECT name, channel_id, kind, value FROM channel_counters WHERE guild_id=? ORDER BY name', ctx.guild.id)
        visible = [(name, channel_id, kind, value) for name, channel_id, kind, value in rows
                   if (channel := ctx.guild.get_channel(channel_id)) and channel.permissions_for(ctx.author).view_channel]
        text = '\n'.join(f'**{discord.utils.escape_markdown(name)}** — <#{channel_id}> ({kind}: {value})' for name, channel_id, kind, value in visible)
        await ctx.send(view=box(ui.TextDisplay('### Counters\n' + (text[:3500] or 'No counters configured.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    async def update_counters(self, guild):
        async with self.lock:
            rows = await db.fetchall('SELECT name, channel_id, kind FROM channel_counters WHERE guild_id=?', guild.id)
            for name, channel_id, kind in rows:
                if kind == 'custom':
                    continue
                channel = guild.get_channel(channel_id)
                if not channel:
                    continue
                count = (guild.member_count or 0) if kind in ('members', 'all') else sum(m.bot for m in guild.members)
                desired = f'{name}: {count}'[:100]
                try:
                    if channel.name != desired:
                        await channel.edit(name=desired, reason='Membership counter update')
                except discord.HTTPException:
                    continue
                await db.execute('UPDATE channel_counters SET value=? WHERE guild_id=? AND name=?', count, guild.id, name)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self.update_counters(member.guild)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self.update_counters(member.guild)


async def setup(bot):
    await bot.add_cog(Counters())
