"""Administrator controls for groups of text channels."""
import discord
import re
from discord.ext import commands

from cogs.rolecontrols import can_manage_member, can_manage_role
from utils.ui import error, success


class BulkChannels(commands.Cog):
    async def permissions(self, ctx, name, value, reason=None):
        changed = failed = 0
        for channel in ctx.guild.text_channels:
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            setattr(overwrite, name, value)
            try:
                audit = f'{reason or "Requested"} by {ctx.author}'[:512]
                await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite, reason=audit)
            except discord.HTTPException:
                failed += 1
            else:
                changed += 1
        suffix = f' · **{failed}** failed.' if failed else '.'
        await ctx.send(view=success(f'Updated **{changed}** channels{suffix}'))

    @commands.command(name='lockall', aliases=['lockdown'], extras={'perm': 'Administrator'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def lockall(self, ctx, *, reason: str = None):
        """Lock every text channel for everyone."""
        await self.permissions(ctx, 'send_messages', False, reason)

    @commands.command(name='unlockall', aliases=['unlockdown'], extras={'perm': 'Administrator'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def unlockall(self, ctx):
        """Clear everyone send restrictions in text channels."""
        await self.permissions(ctx, 'send_messages', None)

    @commands.command(name='hideall', extras={'perm': 'Administrator'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def hideall(self, ctx):
        """Hide text channels from everyone."""
        await self.permissions(ctx, 'view_channel', False)

    @commands.command(name='unhideall', extras={'perm': 'Administrator'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def unhideall(self, ctx):
        """Clear everyone visibility restrictions in text channels."""
        await self.permissions(ctx, 'view_channel', None)

    @commands.command(name='slowmodeall', extras={'perm': 'Manage Channels', 'usage': 'slowmodeall <seconds>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def slowmodeall(self, ctx, seconds: int):
        """Set slowmode in every text channel."""
        if not 0 <= seconds <= 21600:
            return await ctx.send(view=error('Choose a duration between 0 and 21,600 seconds.'))
        changed = failed = 0
        for channel in ctx.guild.text_channels:
            try:
                await channel.edit(slowmode_delay=seconds, reason=f'Requested by {ctx.author}')
            except discord.HTTPException:
                failed += 1
            else:
                changed += 1
        suffix = f' · **{failed}** failed.' if failed else '.'
        await ctx.send(view=success(f'Slowmode updated in **{changed}** channels{suffix}'))

    async def role_visibility(self, ctx, role, only_allowed):
        if not role.is_default() and not can_manage_role(ctx, role):
            return await ctx.send(view=error('That role is managed or above your or my highest role.'))
        changed = failed = 0
        for channel in ctx.guild.channels:
            overwrite = channel.overwrites_for(role)
            if overwrite.view_channel is not True and (only_allowed or overwrite.view_channel is None):
                continue
            overwrite.view_channel = None
            try:
                await channel.set_permissions(role, overwrite=overwrite, reason=f'Requested by {ctx.author}')
                changed += 1
            except discord.HTTPException:
                failed += 1
        await ctx.send(view=success(f'Updated **{changed}** channels · **{failed}** failed.'))

    @commands.command(name='hider')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True, manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def hider(self, ctx, role: discord.Role):
        """Clear explicit view allows for a role across channels."""
        await self.role_visibility(ctx, role, True)

    @commands.command(name='unhider')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True, manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def unhider(self, ctx, role: discord.Role):
        """Clear explicit view allows and denies for a role across channels."""
        await self.role_visibility(ctx, role, False)

    @commands.command(name='denyperm')
    @commands.guild_only()
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def denyperm(self, ctx, target: discord.Role | discord.Member, permission: str):
        """Deny a channel permission for a role or member."""
        if isinstance(target, discord.Role):
            if not target.is_default() and not can_manage_role(ctx, target):
                return await ctx.send(view=error('I cannot manage that role.'))
        elif not can_manage_member(ctx, target):
            return await ctx.send(view=error('I cannot manage that member.'))
        name = re.sub(r'(?<!^)(?=[A-Z])', '_', permission).lower()
        if name not in discord.PermissionOverwrite.VALID_NAMES:
            return await ctx.send(view=error('Unknown channel permission.'))
        overwrite = ctx.channel.overwrites_for(target)
        setattr(overwrite, name, False)
        await ctx.channel.set_permissions(target, overwrite=overwrite, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Denied **{name.replace("_", " ")}** in this channel.'))


async def setup(bot):
    await bot.add_cog(BulkChannels())
