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
        guild = ctx.guild
        reason = f'Jail setup by {ctx.author}'[:512]
        role = next((role for role in guild.roles if role.name.casefold() == 'jailed'), None)
        if role and role.permissions.administrator:
            return await ctx.send(view=error('The existing Jailed role has Administrator, which bypasses channel restrictions.'))
        if not role:
            role = await guild.create_role(name='Jailed', colour=discord.Colour(0x808080),
                                           permissions=discord.Permissions.none(), reason=reason)
        log = discord.utils.get(guild.text_channels, name='jail-log')
        if not log:
            log = await guild.create_text_channel('jail-log', overwrites={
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
        text = (f'### Jail Setup\n**Role:** {role.mention}\n**Jail:** {jail.mention}\n**Log:** {log.mention}\n'
                f'**Channels updated:** {changed}\n**Failed:** {failed}\n'
                '-# This setup denies writing and reactions; it does not hide existing channels.')
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(JailSetup())
