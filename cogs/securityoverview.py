"""Read-only overview of the server's current protections."""
import discord
from discord import ui
from discord.ext import commands

from cogs.automod import get_cfg
from cogs.security import antinuke_row
from cogs.help import command_view
from utils.ui import ACCENT, box


class SecurityView(ui.LayoutView):
    def __init__(self, cog, ctx, title, text):
        super().__init__(timeout=600)
        self.cog, self.ctx, self.title = cog, ctx, title
        refresh = ui.Button(label='Refresh', style=discord.ButtonStyle.secondary, emoji='🔄')
        guide = ui.Button(label='Commands', style=discord.ButtonStyle.secondary)
        refresh.callback = self.refresh
        guide.callback = self.guide
        self.add_item(ui.Container(ui.TextDisplay(text), ui.Separator(), ui.ActionRow(refresh, guide), accent_colour=ACCENT))

    async def interaction_check(self, interaction):
        if (interaction.user.id != self.ctx.author.id or interaction.guild_id != self.ctx.guild.id or
                not interaction.user.guild_permissions.administrator):
            await interaction.response.send_message('This menu requires the administrator who opened it.', ephemeral=True)
            return False
        return True

    async def refresh(self, interaction):
        text = await self.cog.summary(self.ctx, self.title)
        await interaction.response.edit_message(view=SecurityView(self.cog, self.ctx, self.title, text),
                                                allowed_mentions=discord.AllowedMentions.none())

    async def guide(self, interaction):
        prefix = getattr(self.ctx, 'clean_prefix', None) or getattr(self.ctx, 'prefix', None) or ','
        text = (f'### Security commands\n`{prefix}antinuke` · protection against destructive actions\n'
                f'`{prefix}antiraid` · join-rate protection\n`{prefix}automod` · moderation rules\n'
                f'`{prefix}riskypermission` · monitored permissions\n`{prefix}riskyroles` · risky roles')
        await interaction.response.send_message(view=box(ui.TextDisplay(text)), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())


class SecurityOverview(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def values(self, guild):
        nuke = await antinuke_row(guild.id)
        raid_cog = self.bot.get_cog('AntiRaid')
        raid = await raid_cog.config(guild.id) if raid_cog else (0, 'kick', 10, 10, 0)
        automod = await get_cfg(guild.id)
        filter_cog = self.bot.get_cog('SourceFilter')
        filter_cfg = filter_cog.configs.get(guild.id, {}) if filter_cog else {}
        return nuke, raid, automod, filter_cfg

    async def summary(self, ctx, title):
        nuke, raid, automod, filtering = await self.values(ctx.guild)
        risk = self.bot.get_cog('RiskSecurity')
        action, permissions = await risk.config(ctx.guild.id) if risk else ('strip', set())
        status = lambda value: 'On' if value else 'Off'
        return (f'### {title}\n-# Current server protection settings\n'
                f'\n**AntiNuke** · {status(nuke and nuke[0])}\n-# Punishment · {(nuke[1] if nuke else "ban")}\n'
                f'**AntiRaid** · {status(raid[0])}\n-# {raid[2]} joins / {raid[3]}s · action {raid[1]}\n'
                f'**AutoMod** · {status(automod and automod["enabled"])}\n'
                f'**Source filter** · {status(filtering.get("enabled"))}\n'
                f'**Risky permissions** · {len(permissions)} monitored\n-# Risky-role action · {action}')

    async def display(self, ctx, title):
        text = await self.summary(ctx, title)
        await ctx.send(view=SecurityView(self, ctx, title, text), allowed_mentions=discord.AllowedMentions.none())

    @commands.group(name='security', invoke_without_command=True, case_insensitive=True,
                    extras={'perm': 'Administrator'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def security(self, ctx):
        """Check how well this server is protected."""
        await ctx.send(view=command_view(ctx, ctx.command))

    @security.command(name='setup', extras={'perm': 'Administrator'})
    async def security_setup(self, ctx):
        """Show current security settings."""
        await self.display(ctx, 'Security')

    @commands.command(name='modconfig')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def modconfig(self, ctx):
        """Show the moderation configuration."""
        await self.display(ctx, 'Moderation Configuration')

    @commands.command(name='sets')
    @commands.guild_only()
    async def sets(self, ctx):
        """Show a summary of server settings."""
        nuke, raid, automod, filtering = await self.values(ctx.guild)
        voice = self.bot.get_cog('VoiceMaster')
        voice_cfg = await voice.cfg(ctx.guild.id) if voice else None
        on = lambda value: 'On' if value else 'Off'
        text = (f'### Server Settings\n**Verification:** {ctx.guild.verification_level}\n'
                f'**Content filter:** {ctx.guild.explicit_content_filter}\n'
                f'**Word filter:** {on(filtering.get("enabled") and filtering.get("words"))}\n'
                f'**Join to Create:** {"Configured" if voice_cfg else "Not set up"}\n'
                f'**AntiNuke:** {on(nuke and nuke[0])}\n**AntiRaid:** {on(raid[0])}\n'
                f'**AutoMod:** {on(automod and automod["enabled"])}')
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SecurityOverview(bot))
