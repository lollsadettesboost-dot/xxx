"""Per-server command availability, including aliases."""
import asyncio

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.checks import CommandDisabledHere, IgnoredCommandUser
from utils.ui import box, error, success

RECOVERY = {'disable', 'enable', 'disabled', 'ignore', 'unignore', 'ignorelist'}


class CommandPolicy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.disabled_commands = {}
        self.ignored_users = {}
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS disabled_commands (
            guild_id INTEGER NOT NULL, command TEXT NOT NULL, PRIMARY KEY (guild_id, command))''')
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS ignored_command_users (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id))''')
        await db.conn.commit()
        for guild_id, name in await db.fetchall('SELECT guild_id, command FROM disabled_commands'):
            self.disabled_commands.setdefault(guild_id, set()).add(name)
        for guild_id, user_id in await db.fetchall('SELECT guild_id, user_id FROM ignored_command_users'):
            self.ignored_users.setdefault(guild_id, set()).add(user_id)
        self.bot.add_check(self.check_command)

    async def cog_unload(self):
        self.bot.remove_check(self.check_command)

    async def check_command(self, ctx):
        if not ctx.guild or not ctx.command:
            return True
        command = ctx.command
        root = command.root_parent or command
        if ctx.author.id in self.ignored_users.get(ctx.guild.id, set()):
            if root.name not in ('ignore', 'unignore', 'ignorelist') or not ctx.author.guild_permissions.administrator:
                raise IgnoredCommandUser()
        if root.name in RECOVERY:
            return True
        blocked = self.disabled_commands.get(ctx.guild.id, set())
        if command.qualified_name.lower() in blocked or root.qualified_name.lower() in blocked:
            raise CommandDisabledHere()
        return True

    def resolve(self, name, guild_id=None):
        name = name.strip().lower()
        custom = self.bot.get_cog('CustomCommands')
        if guild_id is not None and custom:
            name = custom.resolve(guild_id, name)
            if name is None:
                return None
            if (guild_id, name) in custom.responses:
                return name
        command = self.bot.get_command(name)
        if not command:
            return None
        root = command.root_parent or command
        return None if root.name in RECOVERY else command.qualified_name.lower()

    @commands.command(name='disable', extras={'perm': 'Manage Server', 'usage': 'disable <command>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def disable(self, ctx, *, name: str):
        """Disable a command and all its aliases in this server."""
        name = self.resolve(name, ctx.guild.id)
        if not name:
            return await ctx.send(view=error('Unknown command or protected recovery command.'))
        async with self.lock:
            await db.execute('INSERT OR IGNORE INTO disabled_commands VALUES (?, ?)', ctx.guild.id, name)
            self.disabled_commands.setdefault(ctx.guild.id, set()).add(name)
        await ctx.send(view=success(f'Command `{name}` disabled.'))

    @commands.command(name='enable', extras={'perm': 'Manage Server', 'usage': 'enable <command>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def enable(self, ctx, *, name: str):
        """Re-enable a command in this server."""
        name = self.resolve(name, ctx.guild.id)
        if not name:
            return await ctx.send(view=error('Unknown command or protected recovery command.'))
        async with self.lock:
            await db.execute('DELETE FROM disabled_commands WHERE guild_id=? AND command=?', ctx.guild.id, name)
            self.disabled_commands.setdefault(ctx.guild.id, set()).discard(name)
        await ctx.send(view=success(f'Command `{name}` enabled.'))

    @commands.command(name='disabled')
    @commands.guild_only()
    async def disabled(self, ctx):
        """List disabled commands in this server."""
        names = sorted(self.disabled_commands.get(ctx.guild.id, set()))
        await ctx.send(view=box(ui.TextDisplay('### Disabled Commands\n' + (', '.join(f'`{name}`' for name in names)[:3500] or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='ignore')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def ignore(self, ctx, member: discord.Member):
        """Toggle ignoring a member's commands in this server."""
        async with self.lock:
            users = self.ignored_users.setdefault(ctx.guild.id, set())
            ignored = member.id not in users
            if ignored:
                await db.execute('INSERT OR IGNORE INTO ignored_command_users VALUES (?, ?)', ctx.guild.id, member.id)
                users.add(member.id)
            else:
                await db.execute('DELETE FROM ignored_command_users WHERE guild_id=? AND user_id=?', ctx.guild.id, member.id)
                users.discard(member.id)
        await ctx.send(view=success(f'Member {"ignored" if ignored else "no longer ignored"}.'))

    @commands.command(name='unignore')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def unignore(self, ctx, member: discord.Member):
        """Stop ignoring a member's commands."""
        async with self.lock:
            await db.execute('DELETE FROM ignored_command_users WHERE guild_id=? AND user_id=?', ctx.guild.id, member.id)
            self.ignored_users.setdefault(ctx.guild.id, set()).discard(member.id)
        await ctx.send(view=success('Member no longer ignored.'))

    @commands.command(name='ignorelist')
    @commands.guild_only()
    async def ignorelist(self, ctx):
        """List members ignored by the bot in this server."""
        users = sorted(self.ignored_users.get(ctx.guild.id, set()))
        await ctx.send(view=box(ui.TextDisplay('### Ignored Members\n' + (', '.join(f'<@{user}>' for user in users)[:3500] or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(CommandPolicy(bot))
