"""Voice moderation and voice-channel settings."""
import discord
from discord.ext import commands
from utils.ui import error, success


def current_voice(ctx, channel=None):
    if channel:
        return channel
    return ctx.author.voice.channel if ctx.author.voice else None


class VoiceControls(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def edit_channel(self, ctx, channel, **changes):
        if not channel:
            return await ctx.send(view=error('Choose a voice channel or join one first.'))
        await channel.edit(reason=f'Requested by {ctx.author}', **changes)
        await ctx.send(view=success('Voice channel updated.'))

    @commands.command(name='vclimit')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def vclimit(self, ctx, channel: discord.VoiceChannel | None = None, limit: int = None):
        if limit is None or not 0 <= limit <= 99:
            return await ctx.send(view=error('Choose a user limit from 0 to 99.'))
        await self.edit_channel(ctx, current_voice(ctx, channel), user_limit=limit)

    @commands.command(name='vcname', aliases=['vcrename'])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def vcname(self, ctx, channel: discord.VoiceChannel | None = None, *, name: str = None):
        if not name or not 1 <= len(name) <= 100:
            return await ctx.send(view=error('Choose a name from 1 to 100 characters.'))
        await self.edit_channel(ctx, current_voice(ctx, channel), name=name)

    @commands.command(name='setbitrate')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def setbitrate(self, ctx, channel: discord.VoiceChannel | None = None, bitrate: int = None):
        if bitrate is None or not 8000 <= bitrate * 1000 <= ctx.guild.bitrate_limit:
            return await ctx.send(view=error(f'Choose 8–{ctx.guild.bitrate_limit // 1000} kbps.'))
        await self.edit_channel(ctx, current_voice(ctx, channel), bitrate=bitrate * 1000)

    async def lock(self, ctx, channel, locked):
        channel = current_voice(ctx, channel)
        if not channel:
            return await ctx.send(view=error('Choose a voice channel or join one first.'))
        overwrite = channel.overwrites_for(ctx.guild.default_role)
        overwrite.connect = False if locked else None
        await channel.set_permissions(ctx.guild.default_role, overwrite=overwrite, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Voice channel **{"locked" if locked else "unlocked"}**.'))

    @commands.command(name='vclock')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def vclock(self, ctx, channel: discord.VoiceChannel = None):
        await self.lock(ctx, channel, True)

    @commands.command(name='vcunlock')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def vcunlock(self, ctx, channel: discord.VoiceChannel = None):
        await self.lock(ctx, channel, False)

    async def deafen(self, ctx, member, value):
        if not member.voice or not member.voice.channel:
            return await ctx.send(view=error('That member is not in a voice channel.'))
        await member.edit(deafen=value, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Member **{"deafened" if value else "undeafened"}**.'))

    @commands.command(name='vcdeafen')
    @commands.guild_only()
    @commands.has_guild_permissions(deafen_members=True)
    @commands.bot_has_guild_permissions(deafen_members=True)
    async def vcdeafen(self, ctx, member: discord.Member):
        await self.deafen(ctx, member, True)

    @commands.command(name='vcundeafen')
    @commands.guild_only()
    @commands.has_guild_permissions(deafen_members=True)
    @commands.bot_has_guild_permissions(deafen_members=True)
    async def vcundeafen(self, ctx, member: discord.Member):
        await self.deafen(ctx, member, False)

    @commands.command(name='vcmove')
    @commands.guild_only()
    @commands.has_guild_permissions(move_members=True)
    @commands.bot_has_guild_permissions(move_members=True)
    async def vcmove(self, ctx, member: discord.Member, channel: discord.VoiceChannel):
        if not member.voice or not member.voice.channel:
            return await ctx.send(view=error('That member is not in a voice channel.'))
        await member.move_to(channel, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success('Member moved.'))


async def setup(bot):
    await bot.add_cog(VoiceControls(bot))
