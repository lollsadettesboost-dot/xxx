"""Read-only overview of the server's current protections."""
import discord
from discord import ui
from discord.ext import commands

from cogs.automod import get_cfg
from cogs.security import antinuke_row
from utils.ui import box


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

    async def display(self, ctx, title):
        nuke, raid, automod, filtering = await self.values(ctx.guild)
        risk = self.bot.get_cog('RiskSecurity')
        action, permissions = await risk.config(ctx.guild.id) if risk else ('strip', set())
        status = lambda value: 'On' if value else 'Off'
        text = (f'### {title}\n**AntiNuke:** {status(nuke and nuke[0])}'
                f' · punishment: {(nuke[1] if nuke else "ban")}\n'
                f'**AntiRaid:** {status(raid[0])} · {raid[1]} · {raid[2]} joins / {raid[3]}s\n'
                f'**AutoMod:** {status(automod and automod["enabled"])}\n'
                f'**Source filter:** {status(filtering.get("enabled"))}\n'
                f'**Risky permissions:** {len(permissions)} monitored · risky-role action: {action}')
        await ctx.send(view=box(ui.TextDisplay(text)), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='security')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def security(self, ctx):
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
