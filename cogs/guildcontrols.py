"""Server settings and channel controls."""
import discord
from discord import ui
from discord.ext import commands
from utils.ui import box, error, success


class GuildControls(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='setname')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def setname(self, ctx, *, name: str):
        if not 2 <= len(name) <= 100:
            return await ctx.send(view=error('Server names must be 2–100 characters.'))
        await ctx.guild.edit(name=name, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success('Server name updated.'))

    @commands.command(name='setdescription', aliases=['setdesc'])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def setdescription(self, ctx, *, description: str = None):
        if description and len(description) > 300:
            return await ctx.send(view=error('Descriptions can be at most 300 characters.'))
        await ctx.guild.edit(description=description, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success('Server description updated.'))

    @commands.command(name='verification')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def verification(self, ctx, level: str):
        levels = {'none': discord.VerificationLevel.none, 'low': discord.VerificationLevel.low,
                  'medium': discord.VerificationLevel.medium, 'high': discord.VerificationLevel.high,
                  'highest': discord.VerificationLevel.highest}
        if level.lower() not in levels:
            return await ctx.send(view=error('Choose none, low, medium, high or highest.'))
        await ctx.guild.edit(verification_level=levels[level.lower()], reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Verification level set to **{level.lower()}**.'))

    @commands.command(name='contentfilter')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def contentfilter(self, ctx, level: str):
        levels = {'disabled': discord.ContentFilter.disabled, 'members': discord.ContentFilter.no_role,
                  'all': discord.ContentFilter.all_members}
        if level.lower() not in levels:
            return await ctx.send(view=error('Choose disabled, members or all.'))
        await ctx.guild.edit(explicit_content_filter=levels[level.lower()], reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Content filter set to **{level.lower()}**.'))

    @commands.command(name='vanity')
    @commands.guild_only()
    async def vanity(self, ctx):
        code = ctx.guild.vanity_url_code
        if not code:
            return await ctx.send(view=error('This server has no vanity URL.'))
        await ctx.send(view=box(ui.TextDisplay(f'Vanity URL: **discord.gg/{code}**')))

    @commands.command(name='boostgoal')
    @commands.guild_only()
    async def boostgoal(self, ctx):
        tier = min(ctx.guild.premium_tier + 1, 3)
        goal = (0, 2, 7, 14)[tier]
        await ctx.send(view=box(ui.TextDisplay(f'**{ctx.guild.premium_subscription_count or 0}/{goal}** boosts for Tier **{tier}**.')))

    @commands.command(name='schedule')
    @commands.guild_only()
    async def schedule(self, ctx):
        events = await ctx.guild.fetch_scheduled_events()
        visible = [event for event in events if event.start_time and
                   (event.channel_id is None or (event.channel and event.channel.permissions_for(ctx.author).view_channel))]
        lines = [f'**{discord.utils.escape_markdown(event.name)}** — <t:{int(event.start_time.timestamp())}:R>' for event in visible[:20]]
        await ctx.send(view=box(ui.TextDisplay('### Scheduled Events\n' + ('\n'.join(lines) or 'None.'))), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='nsfwcheck')
    @commands.guild_only()
    async def nsfwcheck(self, ctx):
        restricted = getattr(ctx.channel, 'is_nsfw', lambda: False)()
        await ctx.send(view=box(ui.TextDisplay(f'This channel is **{"age-restricted" if restricted else "not age-restricted"}**.')))

    @commands.command(name='nsfw')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def nsfw(self, ctx):
        if not isinstance(ctx.channel, discord.TextChannel):
            return await ctx.send(view=error('Use this in a text channel.'))
        value = not ctx.channel.nsfw
        await ctx.channel.edit(nsfw=value, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Age restriction **{"enabled" if value else "disabled"}**.'))

    @commands.command(name='sfw')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def sfw(self, ctx, channel: discord.TextChannel = None):
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel):
            return await ctx.send(view=error('Choose a text channel.'))
        await channel.edit(nsfw=False, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success('Age restriction disabled.'))

    @commands.command(name='channelpos')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def channelpos(self, ctx, channel: discord.TextChannel | None = None, position: int = None):
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel) or position is None or position < 0:
            return await ctx.send(view=error('Position must be zero or higher.'))
        await channel.edit(position=position, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Channel moved to position **{position}**.'))


async def setup(bot):
    await bot.add_cog(GuildControls(bot))
