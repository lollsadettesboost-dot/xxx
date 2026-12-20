"""Server-specific command responses and aliases, dispatched once by the bot."""
import asyncio
import re

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, success

NAME = re.compile(r'^[a-z0-9][a-z0-9_-]{0,99}$')


class CustomCommands(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.responses = {}
        self.aliases = {}
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS custom_responses (guild_id INTEGER, name TEXT, response TEXT, PRIMARY KEY(guild_id, name));
            CREATE TABLE IF NOT EXISTS custom_aliases (guild_id INTEGER, name TEXT, target TEXT, PRIMARY KEY(guild_id, name));
        ''')
        await db.conn.commit()
        self.responses = {(g, n): response for g, n, response in await db.fetchall('SELECT guild_id, name, response FROM custom_responses')}
        self.aliases = {(g, n): target for g, n, target in await db.fetchall('SELECT guild_id, name, target FROM custom_aliases')}

    def resolve(self, guild_id, name):
        seen = set()
        while (guild_id, name) in self.aliases:
            if name in seen or len(seen) >= 32:
                return None
            seen.add(name)
            name = self.aliases[guild_id, name]
        return name

    def exists(self, guild_id, name):
        return bool(self.bot.get_command(name) or (guild_id, name) in self.responses or (guild_id, name) in self.aliases)

    async def process(self, ctx):
        name = (ctx.invoked_with or '').lower()
        guild_id = ctx.guild.id
        resolved = self.resolve(guild_id, name)
        if not resolved:
            return False
        command = self.bot.get_command(resolved)
        if command and resolved != name:
            ctx.command = command
            await self.bot.invoke(ctx)
            return True
        response = self.responses.get((guild_id, resolved))
        if response is None:
            return False
        policy = self.bot.get_cog('CommandPolicy')
        if policy and ctx.author.id in policy.ignored_users.get(guild_id, set()):
            return True
        if policy and {name, resolved} & policy.moderation_custom.get(guild_id, set()):
            return True
        if policy and {name, resolved} & policy.disabled_commands.get(guild_id, set()):
            await ctx.send(view=error('That command is disabled in this server.'))
            return True
        response = response.replace('{user}', ctx.author.mention).replace('{server}', ctx.guild.name).replace('{count}', str(ctx.guild.member_count))
        await ctx.send(view=box(ui.TextDisplay(response[:3800])), allowed_mentions=discord.AllowedMentions(users=[ctx.author], roles=False, everyone=False))
        return True

    @commands.group(name='cc', invoke_without_command=True, case_insensitive=True, extras={'perm': 'Manage Server'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def cc(self, ctx):
        """Manage custom responses for this server."""
        await ctx.send(view=error('Use `cc add`, `cc remove` or `cc list`.'))

    @cc.command(name='add', extras={'usage': 'cc add <name> <response>'})
    @commands.has_guild_permissions(manage_guild=True)
    async def cc_add(self, ctx, name: str, *, response: str):
        name = name.lower()
        if not NAME.fullmatch(name) or len(response) > 3500:
            return await ctx.send(view=error('Choose a valid name and a response of at most 3500 characters.'))
        async with self.lock:
            if self.bot.get_command(name) or (ctx.guild.id, name) in self.aliases:
                return await ctx.send(view=error('That name already belongs to a command or alias.'))
            await db.execute('INSERT OR REPLACE INTO custom_responses VALUES (?, ?, ?)', ctx.guild.id, name, response)
            self.responses[ctx.guild.id, name] = response
        await ctx.send(view=success(f'Custom command `{name}` saved.'))

    @cc.command(name='remove', aliases=['delete'])
    @commands.has_guild_permissions(manage_guild=True)
    async def cc_remove(self, ctx, name: str):
        name = name.lower()
        async with self.lock:
            await db.execute('DELETE FROM custom_responses WHERE guild_id=? AND name=?', ctx.guild.id, name)
            self.responses.pop((ctx.guild.id, name), None)
        await ctx.send(view=success(f'Custom command `{name}` removed.'))

    @cc.command(name='list')
    @commands.has_guild_permissions(manage_guild=True)
    async def cc_list(self, ctx):
        names = sorted(n for (g, n) in self.responses if g == ctx.guild.id)
        await ctx.send(view=box(ui.TextDisplay('### Custom Commands\n' + (', '.join(f'`{n}`' for n in names)[:3500] or 'None.'))))

    @commands.group(name='alias', invoke_without_command=True, case_insensitive=True, extras={'perm': 'Manage Server'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def alias(self, ctx):
        """Manage command aliases for this server."""
        await ctx.send(view=error('Use `alias add`, `alias remove` or `alias list`.'))

    @alias.command(name='add', extras={'usage': 'alias add <alias> <command>'})
    @commands.has_guild_permissions(manage_guild=True)
    async def alias_add(self, ctx, name: str, target: str):
        name, target = name.lower(), target.lower()
        if not NAME.fullmatch(name) or not NAME.fullmatch(target):
            return await ctx.send(view=error('Choose valid command names.'))
        async with self.lock:
            resolved = self.resolve(ctx.guild.id, target)
            if self.exists(ctx.guild.id, name) or not resolved or name == resolved or not self.exists(ctx.guild.id, resolved):
                return await ctx.send(view=error('Choose an unused alias and an existing command.'))
            await db.execute('INSERT INTO custom_aliases VALUES (?, ?, ?)', ctx.guild.id, name, resolved)
            self.aliases[ctx.guild.id, name] = resolved
        await ctx.send(view=success(f'`{name}` is now an alias for `{resolved}`.'))

    @alias.command(name='remove', aliases=['delete'])
    @commands.has_guild_permissions(manage_guild=True)
    async def alias_remove(self, ctx, name: str):
        name = name.lower()
        async with self.lock:
            await db.execute('DELETE FROM custom_aliases WHERE guild_id=? AND name=?', ctx.guild.id, name)
            self.aliases.pop((ctx.guild.id, name), None)
        await ctx.send(view=success(f'Alias `{name}` removed.'))

    @alias.command(name='list')
    @commands.has_guild_permissions(manage_guild=True)
    async def alias_list(self, ctx):
        items = sorted((n, t) for (g, n), t in self.aliases.items() if g == ctx.guild.id)
        body = '\n'.join(f'`{n}` → `{t}`' for n, t in items)[:3500] or 'None.'
        await ctx.send(view=box(ui.TextDisplay('### Aliases\n' + body)))


async def setup(bot):
    await bot.add_cog(CustomCommands(bot))
