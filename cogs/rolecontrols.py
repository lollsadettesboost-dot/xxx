"""Additional role and nickname controls."""
import discord
import re
from discord import ui
from discord.ext import commands
from utils.ui import box, error, success


def can_manage_role(ctx, role):
    return (not role.is_default() and not role.managed and role < ctx.guild.me.top_role
            and (ctx.author.id == ctx.guild.owner_id or role < ctx.author.top_role))


def can_manage_member(ctx, member):
    return (member.id != ctx.guild.owner_id and member.id != ctx.guild.me.id
            and member.top_role < ctx.guild.me.top_role
            and (ctx.author.id == ctx.guild.owner_id or member.top_role < ctx.author.top_role))


class RoleControls(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def edit_role(self, ctx, role, **changes):
        if not can_manage_role(ctx, role):
            return await ctx.send(view=error('That role is managed or above your or my highest role.'))
        await role.edit(reason=f'Requested by {ctx.author}', **changes)
        await ctx.send(view=success(f'Updated **{discord.utils.escape_markdown(role.name)}**.'))

    @commands.command(name='rolecolor')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def rolecolor(self, ctx, role: discord.Role, colour: discord.Colour):
        await self.edit_role(ctx, role, colour=colour)

    @commands.command(name='rolehoist')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def rolehoist(self, ctx, role: discord.Role):
        await self.edit_role(ctx, role, hoist=not role.hoist)

    @commands.command(name='rolemention', aliases=['pingrole'])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def rolemention(self, ctx, role: discord.Role):
        await self.edit_role(ctx, role, mentionable=not role.mentionable)

    @commands.command(name='rolepos')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def rolepos(self, ctx, role: discord.Role, position: int):
        ceiling = ctx.guild.me.top_role.position
        if ctx.author.id != ctx.guild.owner_id:
            ceiling = min(ceiling, ctx.author.top_role.position)
        if not 1 <= position < ceiling:
            return await ctx.send(view=error('Choose a position below both highest roles.'))
        await self.edit_role(ctx, role, position=position)

    @commands.command(name='roleperms')
    @commands.guild_only()
    async def roleperms(self, ctx, role: discord.Role):
        names = [name.replace('_', ' ').title() for name, value in role.permissions if value]
        await ctx.send(view=box(ui.TextDisplay(f'### Permissions: {discord.utils.escape_markdown(role.name)}\n' + (', '.join(names) or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    async def edit_nick(self, ctx, member, nick):
        if not can_manage_member(ctx, member):
            return await ctx.send(view=error('That member is above your or my highest role.'))
        await member.edit(nick=nick, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Updated nickname for **{discord.utils.escape_markdown(member.display_name)}**.'))

    @commands.command(name='resetnick')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_nicknames=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def resetnick(self, ctx, member: discord.Member):
        await self.edit_nick(ctx, member, None)

    @commands.command(name='decancer')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_nicknames=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def decancer(self, ctx, member: discord.Member):
        nick = ''.join(c for c in member.display_name if ' ' <= c <= '~').strip() or 'Cleaned Nick'
        await self.edit_nick(ctx, member, nick[:32])

    @commands.command(name='modnick')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_nicknames=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def modnick(self, ctx, member: discord.Member, *, nick: str):
        if not 1 <= len(nick) <= 32:
            return await ctx.send(view=error('Nicknames must be 1–32 characters.'))
        await self.edit_nick(ctx, member, nick)

    async def mass_role(self, ctx, action, role, include_bots=False):
        if not can_manage_role(ctx, role):
            return await ctx.send(view=error('That role is managed or above your or my highest role.'))
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        count = 0
        for member in ctx.guild.members:
            if (not include_bots and member.bot) or not can_manage_member(ctx, member):
                continue
            if (action == 'add') == (role in member.roles):
                continue
            try:
                if action == 'add':
                    await member.add_roles(role, reason=f'Requested by {ctx.author}')
                else:
                    await member.remove_roles(role, reason=f'Requested by {ctx.author}')
                count += 1
            except discord.HTTPException:
                pass
        await ctx.send(view=success(f'Updated **{count}** members.'))

    @commands.command(name='massrole')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def massrole(self, ctx, action: str, role: discord.Role):
        action = action.lower()
        if action not in ('add', 'remove'):
            return await ctx.send(view=error('Choose `add` or `remove`.'))
        await self.mass_role(ctx, action, role)

    @commands.command(name='roleaddall')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def roleaddall(self, ctx, role: discord.Role):
        await self.mass_role(ctx, 'add', role, include_bots=True)

    @commands.command(name='roleremoveall')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def roleremoveall(self, ctx, role: discord.Role):
        await self.mass_role(ctx, 'remove', role, include_bots=True)

    async def mass_nickname(self, ctx, mode, nickname=None, include_bots=False):
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        count = 0
        for member in ctx.guild.members:
            if (member.bot and not include_bots) or not can_manage_member(ctx, member):
                continue
            if mode == 'reset':
                if not member.nick:
                    continue
                value = None
            elif mode == 'dehoist':
                original = member.nick or member.name
                value = re.sub(r'^[^a-zA-Z0-9]+', '', original) or 'Dehoisted'
                if value == original:
                    continue
            else:
                value = nickname
            try:
                await member.edit(nick=value, reason=f'Requested by {ctx.author}')
                count += 1
            except discord.HTTPException:
                pass
        await ctx.send(view=success(f'Updated **{count}** nicknames.'))

    @commands.command(name='massnick')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def massnick(self, ctx, *, nickname: str = None):
        if nickname and len(nickname) > 32:
            return await ctx.send(view=error('Nicknames can be at most 32 characters.'))
        await self.mass_nickname(ctx, 'set', nickname)

    @commands.command(name='resetallnicks')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def resetallnicks(self, ctx):
        await self.mass_nickname(ctx, 'reset', include_bots=True)

    @commands.command(name='dehoist', aliases=['dehoistall'])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_nicknames=True)
    @commands.bot_has_guild_permissions(manage_nicknames=True)
    async def dehoist(self, ctx):
        await self.mass_nickname(ctx, 'dehoist', include_bots=ctx.invoked_with != 'dehoistall')

    async def strip_roles(self, ctx, member, staff_only):
        if not can_manage_member(ctx, member):
            return await ctx.send(view=error('That member is above your or my highest role.'))
        if not staff_only and member.premium_since and not await self.bot.is_owner(ctx.author):
            return await ctx.send(view=error('This booster is protected from role stripping.'))
        staff_permissions = ('administrator', 'ban_members', 'kick_members', 'manage_messages', 'manage_roles', 'manage_guild', 'moderate_members')
        roles = [role for role in member.roles if can_manage_role(ctx, role) and
                 (not staff_only or any(getattr(role.permissions, permission) for permission in staff_permissions))]
        count = 0
        for role in roles:
            try:
                await member.remove_roles(role, reason=f'Requested by {ctx.author}')
                count += 1
            except discord.HTTPException:
                pass
        await ctx.send(view=success(f'Removed **{count}** roles.'))

    @commands.command(name='strip')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def strip(self, ctx, member: discord.Member):
        await self.strip_roles(ctx, member, False)

    @commands.command(name='staffstrip')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def staffstrip(self, ctx, member: discord.Member):
        await self.strip_roles(ctx, member, True)

    @commands.command(name='copy', extras={'usage': 'copy <source role> <target role or new name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True, manage_channels=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def copy(self, ctx, source: discord.Role, *, target: str):
        """Copy a role's settings and accessible channel overrides."""
        if source.is_default() or source >= ctx.guild.me.top_role or (ctx.author.id != ctx.guild.owner_id and source >= ctx.author.top_role):
            return await ctx.send(view=error('The source role must be below both highest roles and cannot be @everyone.'))
        author_perms = ctx.author.guild_permissions
        if ctx.author.id != ctx.guild.owner_id and not author_perms.administrator and source.permissions.value & ~author_perms.value:
            return await ctx.send(view=error('The source role has permissions you do not have.'))
        try:
            destination = await commands.RoleConverter().convert(ctx, target)
        except commands.BadArgument:
            destination = None
        if destination and (destination.id == source.id or not can_manage_role(ctx, destination)):
            return await ctx.send(view=error('Choose a different, manageable target role.'))
        if not destination and (not target.strip() or target.isdigit() or re.fullmatch(r'<@&\d+>', target)):
            return await ctx.send(view=error('Target role not found.'))
        reason = f'Role copied by {ctx.author}'[:512]
        settings = {'permissions': source.permissions, 'colour': source.colour, 'hoist': source.hoist,
                    'mentionable': source.mentionable, 'reason': reason}
        if destination:
            await destination.edit(**settings)
        else:
            destination = await ctx.guild.create_role(name=target.strip()[:100], **settings)
            try:
                await destination.edit(position=source.position, reason=reason)
            except discord.HTTPException:
                pass
        icon_failed = False
        try:
            icon = source.display_icon
            if isinstance(icon, discord.Asset):
                icon = await icon.read()
            await destination.edit(display_icon=icon, reason=reason)
        except discord.HTTPException:
            icon_failed = True
        changed = failed = 0
        for channel in ctx.guild.channels:
            overwrites = channel.overwrites
            if source not in overwrites and destination not in overwrites:
                continue
            actor = channel.permissions_for(ctx.author)
            bot = channel.permissions_for(ctx.guild.me)
            if not actor.view_channel or not actor.manage_roles or not bot.manage_roles:
                failed += 1
                continue
            overwrite = channel.overwrites_for(source) if source in overwrites else None
            if (overwrite and ctx.author.id != ctx.guild.owner_id and not actor.administrator and
                    overwrite.pair()[0].value & ~actor.value):
                failed += 1
                continue
            try:
                await channel.set_permissions(destination, overwrite=overwrite, reason=reason)
                changed += 1
            except discord.HTTPException:
                failed += 1
        note = ' Icon could not be copied.' if icon_failed else ''
        await ctx.send(view=success(f'Role copied · **{changed}** channel overrides updated · **{failed}** failed.{note}'))


async def setup(bot):
    await bot.add_cog(RoleControls(bot))
