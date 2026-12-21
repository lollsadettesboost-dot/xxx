"""Per-server command availability, including aliases."""
import asyncio

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.banners import banner
from utils.checks import CommandDisabledHere, IgnoredCommandUser, ModerationCommandDisabled
from utils.components import Owned, TextModal, button, header, panel, row
from utils.ui import box, error, sep, success

RECOVERY = {'disable', 'enable', 'disabled', 'ignore', 'unignore', 'ignorelist', 'moderation'}
MODERATION_COMMANDS = set('''
    ar rr afk ban bans botclear case cases clearhistory clearnotes clearreactions clearwarn
    decancer deleteallinvites deleteinvite dehoist deletecase denyperm editcase fn history hide
    hideall hider kick lock lockall massnick massrole modhistory modstats modnick mute mutehistory nick note notes nuke purge
    removeafk resetallnicks resetnick role roleaddall rolecolor rolecreate roledelete rolehoist
    roleicon rolemention rolepos roleremoveall selfpurge slowmode slowmodeall slowmodechannel
    softban staffstrip strip tempban temprole unban unhide unhideall unhider unlock unlockall unreact
    unmute vcdeafen vcmove vcundeafen warn warnings
'''.split())


class ModerationPanel(Owned):
    """An AutoMod-style panel for the server's moderation command policy."""
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        self.guild_id = ctx.guild.id

    def guard_admin(self, callback):
        async def checked(interaction):
            perms = interaction.user.guild_permissions
            if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                    not (perms.manage_guild or perms.administrator)):
                return await interaction.response.send_message('Manage Server permission is required.', ephemeral=True)
            await callback(interaction)
        return checked

    def view(self):
        enabled = self.cog.moderation_enabled.get(self.guild_id, True)
        blocked = sorted(self.cog.moderation_custom.get(self.guild_id, set()))
        async def toggle(interaction):
            await self.cog.set_moderation(self.guild_id, not enabled)
            await interaction.response.edit_message(view=self.view())
        async def manage(interaction):
            async def save(modal_interaction, values):
                perms = modal_interaction.user.guild_permissions
                if (modal_interaction.user.id != self.author_id or modal_interaction.guild_id != self.guild_id or
                        not (perms.manage_guild or perms.administrator)):
                    return await modal_interaction.response.send_message('Manage Server permission is required.', ephemeral=True)
                action, name = values[0].strip().lower(), values[1].strip()
                if action not in ('add', 'remove'):
                    return await modal_interaction.response.send_message('Use add or remove.', ephemeral=True)
                message = await self.cog.set_moderation_command(self.guild_id, name, action == 'add')
                if message:
                    return await modal_interaction.response.send_message(message, ephemeral=True)
                await modal_interaction.response.edit_message(view=self.view())
            await interaction.response.send_modal(TextModal('Moderation Commands', [
                ('Action', 'add', False, True, 'add or remove'),
                ('Command', '', False, True, 'Command or alias'),
            ], save))
        text = (f'### Moderation Commands\n**Status:** {"On" if enabled else "Off"}\n'
                f'**Custom blocks:** {", ".join(f"`{name}`" for name in blocked)[:2500] or "None"}\n'
                '-# Off pauses moderation commands. Custom blocks stay active until removed.')
        return panel(banner('liability'), header(self.ctx.guild, '> Manage moderation commands.'), sep(), ui.TextDisplay(text), sep(),
                     row(button('Disable' if enabled else 'Enable', self.guard_admin(toggle)),
                         button('Manage Commands', self.guard_admin(manage))))


class CommandPolicy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.disabled_commands = {}
        self.ignored_users = {}
        self.moderation_enabled = {}
        self.moderation_custom = {}
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS disabled_commands (
            guild_id INTEGER NOT NULL, command TEXT NOT NULL, PRIMARY KEY (guild_id, command))''')
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS ignored_command_users (
            guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id))''')
        await db.conn.execute('CREATE TABLE IF NOT EXISTS moderation_policy (guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL)')
        await db.conn.execute('CREATE TABLE IF NOT EXISTS moderation_policy_commands (guild_id INTEGER NOT NULL, command TEXT NOT NULL, PRIMARY KEY (guild_id, command))')
        await db.conn.commit()
        for guild_id, name in await db.fetchall('SELECT guild_id, command FROM disabled_commands'):
            self.disabled_commands.setdefault(guild_id, set()).add(name)
        for guild_id, user_id in await db.fetchall('SELECT guild_id, user_id FROM ignored_command_users'):
            self.ignored_users.setdefault(guild_id, set()).add(user_id)
        self.moderation_enabled = {gid: bool(enabled) for gid, enabled in await db.fetchall('SELECT guild_id, enabled FROM moderation_policy')}
        for gid, name in await db.fetchall('SELECT guild_id, command FROM moderation_policy_commands'):
            self.moderation_custom.setdefault(gid, set()).add(name)
        self.bot.add_check(self.check_command)

    async def cog_unload(self):
        self.bot.remove_check(self.check_command)

    async def check_command(self, ctx):
        if not ctx.guild or not ctx.command:
            return True
        command = ctx.command
        root = command.root_parent or command
        if ctx.author.id in self.ignored_users.get(ctx.guild.id, set()):
            perms = ctx.author.guild_permissions
            recover_moderation = root.name == 'moderation' and (perms.administrator or perms.manage_guild)
            recover_ignore = root.name in ('ignore', 'unignore', 'ignorelist') and perms.administrator
            if not (recover_moderation or recover_ignore):
                raise IgnoredCommandUser()
        if root.name in RECOVERY:
            return True
        blocked = self.disabled_commands.get(ctx.guild.id, set())
        custom = self.moderation_custom.get(ctx.guild.id, set())
        names = {command.qualified_name.lower(), root.qualified_name.lower()}
        if names & custom or (root.name in MODERATION_COMMANDS and
                              (names & blocked or not self.moderation_enabled.get(ctx.guild.id, True))):
            raise ModerationCommandDisabled()
        if names & blocked:
            raise CommandDisabledHere()
        return True

    async def set_moderation(self, guild_id, enabled):
        async with self.lock:
            await db.execute('INSERT OR REPLACE INTO moderation_policy VALUES (?,?)', guild_id, int(enabled))
            self.moderation_enabled[guild_id] = enabled

    async def set_moderation_command(self, guild_id, name, add):
        name = self.resolve(name, guild_id)
        if not name:
            return 'Unknown command or protected recovery command.'
        async with self.lock:
            if add:
                await db.execute('INSERT OR IGNORE INTO moderation_policy_commands VALUES (?,?)', guild_id, name)
                self.moderation_custom.setdefault(guild_id, set()).add(name)
            else:
                await db.execute('DELETE FROM moderation_policy_commands WHERE guild_id=? AND command=?', guild_id, name)
                self.moderation_custom.setdefault(guild_id, set()).discard(name)
        return None

    @commands.group(name='moderation', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def moderation(self, ctx):
        """Manage the server's moderation command policy."""
        await ctx.send(view=ModerationPanel(ctx, self).view())

    @moderation.command(name='on', aliases=['enable'])
    @commands.has_guild_permissions(manage_guild=True)
    async def moderation_on(self, ctx):
        await self.set_moderation(ctx.guild.id, True)
        await ctx.send(view=success('Moderation commands enabled. Custom blocks remain active.'))

    @moderation.command(name='off', aliases=['disable'])
    @commands.has_guild_permissions(manage_guild=True)
    async def moderation_off(self, ctx):
        await self.set_moderation(ctx.guild.id, False)
        await ctx.send(view=success('Moderation commands disabled.'))

    @moderation.command(name='add')
    @commands.has_guild_permissions(manage_guild=True)
    async def moderation_add(self, ctx, *, name: str):
        message = await self.set_moderation_command(ctx.guild.id, name, True)
        await ctx.send(view=error(message) if message else success('Command added to moderation blocks.'))

    @moderation.command(name='remove', aliases=['del'])
    @commands.has_guild_permissions(manage_guild=True)
    async def moderation_remove(self, ctx, *, name: str):
        message = await self.set_moderation_command(ctx.guild.id, name, False)
        await ctx.send(view=error(message) if message else success('Command removed from moderation blocks.'))

    @moderation.command(name='status', aliases=['list'])
    @commands.has_guild_permissions(manage_guild=True)
    async def moderation_status(self, ctx):
        await ctx.send(view=ModerationPanel(ctx, self).view())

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
