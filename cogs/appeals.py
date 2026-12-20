"""Send a moderation appeal to the relevant server owner."""
import discord
from discord import ui
from discord.ext import commands
from utils.ui import box, error, success


class Appeals(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='appeal', extras={'usage': 'appeal [server ID in DMs] <reason>'})
    @commands.cooldown(1, 60, commands.BucketType.user)
    async def appeal(self, ctx, *, text: str):
        """Send an appeal to a server owner; in DMs include the server ID first."""
        guild = ctx.guild
        reason = text.strip()
        if not guild:
            guild_id, separator, reason = reason.partition(' ')
            if not separator or not guild_id.isdigit():
                return await ctx.send(view=error('In DMs use `appeal <server ID> <reason>`.'))
            guild = self.bot.get_guild(int(guild_id))
        if not guild or not reason.strip():
            return await ctx.send(view=error('Server not found or appeal reason is empty.'))
        owner = guild.owner or self.bot.get_user(guild.owner_id)
        if owner is None:
            try:
                owner = await self.bot.fetch_user(guild.owner_id)
            except discord.HTTPException:
                return await ctx.send(view=error('I could not contact that server owner.'))
        content = f'### Moderation Appeal\n**Server:** {discord.utils.escape_markdown(guild.name)}\n**User:** {discord.utils.escape_markdown(str(ctx.author))} (`{ctx.author.id}`)\n**Reason:** {reason[:1800]}'
        try:
            await owner.send(view=box(ui.TextDisplay(content)),
                             allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not deliver the appeal to that server owner.'))
        await ctx.send(view=success('Your appeal was sent to the server owner.'))


async def setup(bot):
    await bot.add_cog(Appeals(bot))
