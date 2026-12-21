"""Create the optional jail role and channels from the source bot."""
import discord
from discord import ui
from discord.ext import commands
from utils.ui import box, error


class JailSetup(commands.Cog):
    @commands.command(name='setup')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True, manage_channels=True)
    async def setup_jail(self, ctx):
        """Set up the Jailed role and its channels."""
        try:
            role, jail, log, changed, failed = await self.configure(ctx.guild, ctx.author)
        except ValueError as exc:
            return await ctx.send(view=error(str(exc)))
        text = (f'### Jail Setup\n**Role:** {role.mention}\n**Jail:** {jail.mention}\n**Log:** {log.mention}\n'
                f'**Channels updated:** {changed}\n**Failed:** {failed}\n'
                '-# This setup denies writing and reactions; it does not hide existing channels.')
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    async def configure(self, guild, actor, *, log_channel=None, automatic=False):
        reason = f'Jail setup by {actor}'[:512]
        role = next((role for role in guild.roles if role.name.casefold() == 'jailed'), None)
        if role and role.permissions.administrator:
            raise ValueError('The existing Jailed role has Administrator, which bypasses channel restrictions.')
        if not role:
            role = await guild.create_role(name='Jailed', colour=discord.Colour(0x808080),
                                           permissions=discord.Permissions.none(), reason=reason)
        if isinstance(role, discord.Role) and not guild.me.top_role > role:
            raise ValueError("**liability** must be higher than the **Jailed** role. In Server Settings → Roles, "
                             "drag liability above it, then run setup again.")
        log = log_channel or discord.utils.get(guild.text_channels, name='logs' if automatic else 'jail-log')
        if automatic and log and log_channel is None:
            if (log.permissions_for(guild.default_role).view_channel or
                    not log.permissions_for(guild.me).send_messages):
                log = None
        if not log:
            log = await guild.create_text_channel('logs' if automatic else 'jail-log', overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
            }, reason=reason)
        jail = discord.utils.get(guild.text_channels, name='jail')
        if not jail:
            jail = await guild.create_text_channel('jail', overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False, send_messages=False),
                role: discord.PermissionOverwrite(view_channel=True, send_messages=True),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
            }, reason=reason)
        changed = failed = 0
        for channel in guild.text_channels:
            if channel.id == jail.id:
                continue
            overwrite = channel.overwrites_for(role)
            overwrite.send_messages = False
            overwrite.add_reactions = False
            overwrite.create_public_threads = False
            overwrite.create_private_threads = False
            try:
                await channel.set_permissions(role, overwrite=overwrite, reason=reason)
                changed += 1
            except discord.HTTPException:
                failed += 1
        return role, jail, log, changed, failed


async def setup(bot):
    await bot.add_cog(JailSetup())
