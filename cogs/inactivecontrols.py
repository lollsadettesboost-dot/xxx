"""Confirmed bulk actions for members missing all selected roles."""
import asyncio
from types import SimpleNamespace

import discord
from discord.ext import commands

from cogs.rolecontrols import can_manage_member, can_manage_role
from utils.components import send_confirm
from utils.ui import error, success


def lacks_roles(member, required):
    return not member.bot and not any(role.id in required for role in member.roles)


class InactiveControls(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.running = set()

    async def members(self, ctx):
        try:
            if not ctx.guild.chunked:
                await ctx.guild.chunk(cache=True)
            return list(ctx.guild.members)
        except (discord.DiscordException, asyncio.TimeoutError):
            await ctx.send(view=error('I could not load the server member list.'))
            return None

    async def roles_exist(self, guild, role_ids):
        try:
            roles = await guild.fetch_roles()
        except (discord.HTTPException, asyncio.TimeoutError):
            return False
        return role_ids <= {role.id for role in roles}

    @commands.group(name='inactive', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(kick_members=True)
    async def inactive(self, ctx):
        """Confirm a kick of members missing every selected role."""
        await ctx.send(view=error('Use `inactive remove <role> [roles...]`.'))

    @inactive.command(name='remove')
    @commands.has_guild_permissions(kick_members=True)
    @commands.bot_has_guild_permissions(kick_members=True)
    async def remove(self, ctx, roles: commands.Greedy[discord.Role]):
        if not roles:
            return await ctx.send(view=error('Choose at least one required role.'))
        members = await self.members(ctx)
        if members is None:
            return
        required = {role.id for role in roles}
        owners = set(self.bot.owner_ids or ())
        if self.bot.owner_id:
            owners.add(self.bot.owner_id)
        targets = [m.id for m in members if m.id not in owners and m.id != ctx.author.id and
                   lacks_roles(m, required) and can_manage_member(ctx, m)][:350]
        if not targets:
            return await ctx.send(view=success('No eligible members are missing all selected roles.'))
        started = False
        async def confirmed(interaction):
            nonlocal started
            if started or ctx.guild.id in self.running:
                return await interaction.response.send_message('A bulk action is already running.', ephemeral=True)
            if not interaction.user.guild_permissions.kick_members or not interaction.guild.me.guild_permissions.kick_members:
                return await interaction.response.send_message('Kick Members permission is required.', ephemeral=True)
            if not await self.roles_exist(interaction.guild, required):
                return await interaction.response.send_message('A required role no longer exists; run the command again.', ephemeral=True)
            started = True
            self.running.add(ctx.guild.id)
            try:
                await interaction.response.defer()
                done = failed = skipped = 0
                for member_id in targets:
                    actor = interaction.guild.get_member(interaction.user.id)
                    if not actor or not actor.guild_permissions.kick_members or not interaction.guild.me.guild_permissions.kick_members or not await self.roles_exist(interaction.guild, required):
                        skipped += len(targets) - done - failed - skipped
                        break
                    try:
                        member = await interaction.guild.fetch_member(member_id)
                    except discord.HTTPException:
                        skipped += 1
                        continue
                    live_ctx = SimpleNamespace(guild=interaction.guild, author=actor)
                    if member.id in owners or not lacks_roles(member, required) or not can_manage_member(live_ctx, member):
                        skipped += 1
                        continue
                    try:
                        await member.kick(reason=f'Confirmed inactive-role removal by {interaction.user}')
                        done += 1
                    except discord.HTTPException:
                        failed += 1
                    await asyncio.sleep(1.1)
                await interaction.followup.send(view=success(f'Kicked **{done}** · failed **{failed}** · skipped **{skipped}**.'), ephemeral=True)
            finally:
                self.running.discard(ctx.guild.id)
        names = ', '.join(discord.utils.escape_mentions(discord.utils.escape_markdown(role.name)) for role in roles)[:900]
        await send_confirm(ctx, f'Kick up to {len(targets)} members missing all of these roles: {names}?', 'Confirm Kick', confirmed)

    @commands.group(name='addr', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    async def addr(self, ctx):
        """Assign a role to members missing every selected role."""
        await ctx.send(view=error('Use `addr inactive <role> | <required roles...>`.'))

    @addr.command(name='inactive')
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def assign_inactive(self, ctx, *, specification: str):
        parts = specification.split('|', 1)
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            return await ctx.send(view=error('Use `addr inactive <role> | <required roles...>`.'))
        converter = commands.RoleConverter()
        try:
            role = await converter.convert(ctx, parts[0].strip())
            required_roles = [await converter.convert(ctx, token) for token in parts[1].split()]
        except commands.BadArgument:
            return await ctx.send(view=error('One of those roles could not be found.'))
        if not can_manage_role(ctx, role):
            return await ctx.send(view=error('That role is managed or above your or my highest role.'))
        members = await self.members(ctx)
        if members is None:
            return
        required = {item.id for item in required_roles}
        targets = [m.id for m in members if lacks_roles(m, required) and role not in m.roles and can_manage_member(ctx, m)]
        if not targets:
            return await ctx.send(view=success('No eligible members are missing all selected roles.'))
        started = False
        async def confirmed(interaction):
            nonlocal started
            if started or ctx.guild.id in self.running:
                return await interaction.response.send_message('A bulk action is already running.', ephemeral=True)
            if not interaction.user.guild_permissions.manage_roles or not interaction.guild.me.guild_permissions.manage_roles or not can_manage_role(ctx, role):
                return await interaction.response.send_message('Manage Roles and the required role hierarchy are needed.', ephemeral=True)
            if not await self.roles_exist(interaction.guild, required | {role.id}):
                return await interaction.response.send_message('A selected role no longer exists; run the command again.', ephemeral=True)
            started = True
            self.running.add(ctx.guild.id)
            try:
                await interaction.response.defer()
                done = failed = skipped = 0
                for member_id in targets:
                    actor = interaction.guild.get_member(interaction.user.id)
                    current_role = interaction.guild.get_role(role.id)
                    live_ctx = SimpleNamespace(guild=interaction.guild, author=actor)
                    if (not actor or not actor.guild_permissions.manage_roles or not interaction.guild.me.guild_permissions.manage_roles or
                            not current_role or not can_manage_role(live_ctx, current_role) or
                            not await self.roles_exist(interaction.guild, required | {role.id})):
                        skipped += len(targets) - done - failed - skipped
                        break
                    try:
                        member = await interaction.guild.fetch_member(member_id)
                    except discord.HTTPException:
                        skipped += 1
                        continue
                    if not lacks_roles(member, required) or current_role in member.roles or not can_manage_member(live_ctx, member):
                        skipped += 1
                        continue
                    try:
                        await member.add_roles(current_role, reason=f'Confirmed inactive-role assignment by {interaction.user}')
                        done += 1
                    except discord.HTTPException:
                        failed += 1
                await interaction.followup.send(view=success(f'Updated **{done}** · failed **{failed}** · skipped **{skipped}**.'), ephemeral=True)
            finally:
                self.running.discard(ctx.guild.id)
        role_name = discord.utils.escape_mentions(discord.utils.escape_markdown(role.name))
        await send_confirm(ctx, f'Add {role_name} to {len(targets)} members missing all selected roles?', 'Confirm Assignment', confirmed)


async def setup(bot):
    await bot.add_cog(InactiveControls(bot))
