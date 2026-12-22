"""Additional user, invite and server lookups."""
import random

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import box, error


class MoreInfo(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def send(self, ctx, title, text):
        await ctx.send(view=box(ui.TextDisplay(f'### {title}\n{text[:3500]}')), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='shared')
    async def shared(self, ctx, user: discord.User = None):
        """Show cached servers shared by you, the bot and a user."""
        target = user or ctx.author
        guilds = [g for g in self.bot.guilds if g.get_member(ctx.author.id) and g.get_member(target.id)]
        names = ', '.join(discord.utils.escape_markdown(g.name) for g in guilds)
        await self.send(ctx, 'Shared Servers', f'**{len(guilds)}** cached servers\n{names or "None found."}')

    @commands.command(name='mutual')
    async def mutual(self, ctx, user: discord.User):
        """Show cached servers shared by you, the bot and a user."""
        await MoreInfo.shared.callback(self, ctx, user)

    @commands.command(name='identify', aliases=['lookup'])
    async def identify(self, ctx, user: discord.User):
        """Show a user's ID, account creation time and bot status."""
        await self.send(ctx, discord.utils.escape_markdown(user.display_name),
                        f'**ID:** `{user.id}`\n**Bot:** {"Yes" if user.bot else "No"}\n**Created:** <t:{int(user.created_at.timestamp())}:R>')

    @commands.command(name='shards')
    async def shards(self, ctx):
        """Show this bot's shard and server count."""
        shard = ctx.guild.shard_id if ctx.guild else 0
        await self.send(ctx, 'Shards', f'**Shard:** {shard or 0}\n**Servers:** {len(self.bot.guilds)}')

    @commands.command(name='guilds')
    @commands.is_owner()
    async def guilds(self, ctx):
        """List servers for the bot owner."""
        lines = [f'**{discord.utils.escape_markdown(g.name)}** ({g.member_count or 0})' for g in self.bot.guilds]
        await self.send(ctx, 'Servers', '\n'.join(lines) or 'None.')

    @commands.command(name='inviteinfo2')
    async def inviteinfo2(self, ctx, code: str):
        """Look up a Discord invite."""
        try:
            invite = await self.bot.fetch_invite(code, with_counts=True)
        except (discord.HTTPException, ValueError):
            return await ctx.send(view=error('Invite not found.'))
        name = discord.utils.escape_markdown(invite.guild.name) if invite.guild else 'Unknown'
        channel = discord.utils.escape_markdown(invite.channel.name) if invite.channel else 'Unknown'
        await self.send(ctx, 'Invite', f'**Server:** {name}\n**Channel:** {channel}\n**Members:** {invite.approximate_member_count or "Unknown"}')

    @commands.command(name='invitetop', aliases=['topinvites'])
    @commands.guild_only()
    async def invitetop(self, ctx):
        """Rank members by tracked invite attributions."""
        rows = await db.fetchall('SELECT inviter_id, COUNT(*) FROM invited_by WHERE guild_id=? GROUP BY inviter_id ORDER BY COUNT(*) DESC LIMIT 10', ctx.guild.id)
        lines = [f'`{index}.` <@{user_id}> — **{count}** invites' for index, (user_id, count) in enumerate(rows, 1)]
        await self.send(ctx, 'Invite Leaderboard', '\n'.join(lines) or 'No invite data tracked yet.')

    @commands.command(name='picperms', extras={'usage': 'picperms [user|role] [channel]'})
    @commands.guild_only()
    async def picperms(self, ctx, target: discord.Member | discord.Role = None,
                       channel: discord.abc.GuildChannel = None):
        """Show a member or role's permissions in a channel you can view."""
        target = target or ctx.author
        channel = channel or ctx.channel
        if (not channel.permissions_for(ctx.author).view_channel or
                not channel.permissions_for(ctx.guild.me).view_channel):
            return await ctx.send(view=error('Both you and I need permission to view that channel.'))
        permissions = [name.replace('_', ' ').title() for name, enabled in channel.permissions_for(target) if enabled]
        await self.send(ctx, 'Channel Permissions', ', '.join(permissions) or 'None.')

    @commands.command(name='boomer')
    @commands.guild_only()
    async def boomer(self, ctx):
        """Find the oldest human Discord account in this server."""
        if not ctx.guild.chunked:
            try:
                await ctx.guild.chunk(cache=True)
            except (discord.HTTPException, discord.ClientException, TimeoutError):
                return await ctx.send(view=error("Couldn't load the server's members."))
        members = [member for member in ctx.guild.members if not member.bot]
        if not members:
            return await ctx.send(view=error('No members found.'))
        oldest = min(members, key=lambda member: member.created_at)
        name = discord.utils.escape_mentions(discord.utils.escape_markdown(oldest.display_name))
        guild = discord.utils.escape_mentions(discord.utils.escape_markdown(ctx.guild.name))
        text = (f'### The boomer of {guild}\n{oldest.mention} · {name}\n'
                f'**Account made** {discord.utils.format_dt(oldest.created_at, "D")} — '
                f'{discord.utils.format_dt(oldest.created_at, "R")}')
        if oldest.joined_at:
            text += f'\n**Joined here** {discord.utils.format_dt(oldest.joined_at, "R")}'
        avatar = getattr(oldest, 'display_avatar', None)
        content = (ui.Section(ui.TextDisplay(text), accessory=ui.Thumbnail(media=str(avatar.url)))
                   if avatar else ui.TextDisplay(text))
        await ctx.send(view=box(content), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='randomhex')
    async def randomhex(self, ctx):
        """Generate a random hexadecimal color."""
        await self.send(ctx, 'Random Color', f'`#{random.randrange(0x1000000):06X}`')

    @commands.command(name='randomuser')
    @commands.guild_only()
    async def randomuser(self, ctx):
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        members = [member for member in ctx.guild.members if not member.bot]
        if not members:
            return await ctx.send(view=error('No members found.'))
        await self.send(ctx, 'Random Member', discord.utils.escape_markdown(random.choice(members).display_name))

    @commands.command(name='approvals')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def approvals(self, ctx):
        """List members awaiting membership screening."""
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        pending = [member for member in ctx.guild.members if member.pending]
        names = '\n'.join(discord.utils.escape_markdown(member.display_name) for member in pending[:30])
        await self.send(ctx, f'Pending Approvals ({len(pending)})', names or 'None.')

    @commands.command(name='discrim')
    @commands.guild_only()
    async def discrim(self, ctx, discriminator: str):
        """Find cached members with a legacy discriminator."""
        if not discriminator.isdigit() or len(discriminator) != 4:
            return await ctx.send(view=error('Choose a four-digit discriminator.'))
        names = [discord.utils.escape_markdown(member.display_name) for member in ctx.guild.members if member.discriminator == discriminator]
        await self.send(ctx, f'Users with #{discriminator}', ', '.join(names[:50]) or 'None found in cache.')


async def setup(bot):
    await bot.add_cog(MoreInfo(bot))
