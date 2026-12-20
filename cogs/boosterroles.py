"""Personal server roles for members who boost the server."""
import asyncio

import discord
from discord.ext import commands
from utils import db
from utils.ui import error, success


class BoosterRoles(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS booster_roles (guild_id INTEGER, user_id INTEGER, role_id INTEGER, PRIMARY KEY(guild_id,user_id))')
        await db.conn.commit()

    async def role_for(self, ctx):
        row = await db.fetchone('SELECT role_id FROM booster_roles WHERE guild_id=? AND user_id=?', ctx.guild.id, ctx.author.id)
        return ctx.guild.get_role(row[0]) if row else None

    @commands.group(name='boosterrole', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def boosterrole(self, ctx):
        """Manage your personal booster role."""
        await ctx.send(view=error('Use `boosterrole create`, `color`, `rename`, `icon` or `delete`.'))

    @boosterrole.command(name='create')
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def booster_create(self, ctx):
        if not ctx.author.premium_since:
            return await ctx.send(view=error('You must boost this server to create a role.'))
        async with self.lock:
            if await self.role_for(ctx):
                return await ctx.send(view=error('You already have a booster role.'))
            role = await ctx.guild.create_role(name=f"{ctx.author.name}'s Role"[:100], colour=discord.Colour(0xFF73FA),
                                               permissions=discord.Permissions.none(), mentionable=False, reason='Personal booster role')
            try:
                await ctx.author.add_roles(role, reason='Personal booster role')
                await db.execute('INSERT OR REPLACE INTO booster_roles VALUES (?, ?, ?)', ctx.guild.id, ctx.author.id, role.id)
            except Exception:
                try:
                    await role.delete(reason='Could not finish assigning booster role')
                except discord.HTTPException:
                    pass
                raise
        await ctx.send(view=success(f'Created booster role **{discord.utils.escape_markdown(role.name)}**.'))

    async def edit(self, ctx, **changes):
        role = await self.role_for(ctx)
        if not role or role.managed or role >= ctx.guild.me.top_role:
            return await ctx.send(view=error('Your booster role is missing or cannot be managed.'))
        await role.edit(reason=f'Booster role updated by {ctx.author}', **changes)
        await ctx.send(view=success('Booster role updated.'))

    @boosterrole.command(name='color', aliases=['colour'])
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def booster_color(self, ctx, colour: discord.Colour):
        await self.edit(ctx, colour=colour)

    @boosterrole.command(name='rename')
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def booster_rename(self, ctx, *, name: str):
        if not 1 <= len(name) <= 100:
            return await ctx.send(view=error('Choose a name of 1–100 characters.'))
        await self.edit(ctx, name=name)

    @boosterrole.command(name='icon')
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def booster_icon(self, ctx, emoji: str):
        await self.edit(ctx, display_icon=emoji)

    @boosterrole.command(name='delete')
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def booster_delete(self, ctx):
        async with self.lock:
            role = await self.role_for(ctx)
            if role:
                if role.managed or role >= ctx.guild.me.top_role:
                    return await ctx.send(view=error('I cannot manage that booster role.'))
                await role.delete(reason=f'Booster role deleted by {ctx.author}')
            await db.execute('DELETE FROM booster_roles WHERE guild_id=? AND user_id=?', ctx.guild.id, ctx.author.id)
        await ctx.send(view=success('Booster role deleted.'))


async def setup(bot):
    await bot.add_cog(BoosterRoles(bot))
