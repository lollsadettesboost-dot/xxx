import os
from discord.ext import commands
from utils import db
from utils.ui import success, error

DEFAULT_PREFIX = (os.getenv("DEFAULT_PREFIX") or ",")


class Prefix(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.group(name="prefix", invoke_without_command=True, extras={"perm": "None"}, case_insensitive=True)
    async def prefix(self, ctx):
        """View the current server prefix."""
        p = await db.get_prefix(ctx.guild.id) or DEFAULT_PREFIX
        await ctx.send(view=success(f"This server's prefix is `{p}`"))

    @prefix.command(name="set", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def prefix_set(self, ctx, new_prefix: str):
        """Change the server prefix."""
        if len(new_prefix) > 5:
            return await ctx.send(view=error("Prefix can be at most 5 characters."))
        await db.set_prefix(ctx.guild.id, new_prefix)
        await ctx.send(view=success(f"Server prefix set to `{new_prefix}`"))

    @prefix.command(name="remove", aliases=["reset"], extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def prefix_remove(self, ctx):
        """Reset the server prefix to default."""
        await db.execute("DELETE FROM guilds WHERE guild_id=?", ctx.guild.id)
        await ctx.send(view=success(f"Server prefix reset to `{DEFAULT_PREFIX}`"))

    @prefix.command(name="self", extras={"perm": "None", "usage": "prefix self [prefix|remove]"})
    async def prefix_self(self, ctx, new_prefix: str = None):
        """Set a personal prefix that works for you everywhere."""
        if not new_prefix:
            row = await db.fetchone("SELECT prefix FROM user_prefixes WHERE user_id=?", ctx.author.id)
            return await ctx.send(view=success(f"Your personal prefix is `{row[0]}`" if row else "You don't have a personal prefix."))
        if new_prefix.lower() in ("remove", "reset", "none"):
            await db.execute("DELETE FROM user_prefixes WHERE user_id=?", ctx.author.id)
            return await ctx.send(view=success("Your personal prefix has been removed."))
        if len(new_prefix) > 5:
            return await ctx.send(view=error("Prefix can be at most 5 characters."))
        await db.execute("INSERT OR REPLACE INTO user_prefixes VALUES (?, ?)", ctx.author.id, new_prefix)
        await ctx.send(view=success(f"Your personal prefix is now `{new_prefix}`"))

    @commands.command(name="setprefix", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def setprefix(self, ctx, new_prefix: str):
        """Change the server prefix."""
        await self.prefix_set(ctx, new_prefix)


async def setup(bot):
    await bot.add_cog(Prefix(bot))
