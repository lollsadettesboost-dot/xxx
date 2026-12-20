"""Server invite and thread utilities."""
import discord
from discord import ui
from discord.ext import commands

from utils.ui import box, error, success


class InviteThreads(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='createinvite', extras={'usage': 'createinvite [max uses] [hours]'})
    @commands.guild_only()
    @commands.has_permissions(create_instant_invite=True)
    @commands.bot_has_permissions(create_instant_invite=True)
    async def createinvite(self, ctx, uses: int = 0, hours: int = 0):
        """Create a server invite for this channel."""
        if not 0 <= uses <= 100 or not 0 <= hours <= 168:
            return await ctx.send(view=error('Uses must be 0–100 and hours must be 0–168.'))
        invite = await ctx.channel.create_invite(max_uses=uses, max_age=hours * 3600, reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Invite created: {invite.url}'), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='listinvites', aliases=['serverinvites', 'invitecheck'])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def listinvites(self, ctx):
        """Show active invites and how many times each was used."""
        invites = await ctx.guild.invites()
        invites.sort(key=lambda invite: invite.uses or 0, reverse=True)
        lines = [f'`{i.code}` — {i.uses or 0} uses, by {discord.utils.escape_markdown(str(i.inviter or "Unknown"))}' for i in invites[:20]]
        await ctx.send(view=box(ui.TextDisplay(f'### Active Invites ({len(invites)})\n' + ('\n'.join(lines) or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='deleteinvite', extras={'usage': 'deleteinvite <code>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def deleteinvite(self, ctx, code: str):
        """Delete an invite belonging to this server."""
        code = code.rstrip('/').rsplit('/', 1)[-1]
        invite = next((i for i in await ctx.guild.invites() if i.code == code), None)
        if not invite:
            return await ctx.send(view=error('Invite not found in this server.'))
        await invite.delete(reason=f'Requested by {ctx.author}')
        await ctx.send(view=success(f'Invite `{code}` deleted.'))

    @commands.command(name='deleteallinvites')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_guild=True)
    async def deleteallinvites(self, ctx):
        """Delete this server's active invites."""
        invites = await ctx.guild.invites()
        removed = 0
        for invite in invites:
            try:
                await invite.delete(reason=f'Requested by {ctx.author}')
                removed += 1
            except discord.HTTPException:
                pass
        await ctx.send(view=success(f'Deleted **{removed}** of **{len(invites)}** invites.'))

    @commands.command(name='firstmessage', extras={'usage': 'firstmessage [channel]'})
    @commands.guild_only()
    async def firstmessage(self, ctx, channel: discord.TextChannel = None):
        """Link to the oldest accessible message in a channel."""
        channel = channel or ctx.channel
        perms = channel.permissions_for(ctx.author)
        bot_perms = channel.permissions_for(ctx.guild.me)
        if not (perms.view_channel and perms.read_message_history and bot_perms.view_channel and bot_perms.read_message_history):
            return await ctx.send(view=error('Both you and I need access to the channel and its message history.'))
        async for message in channel.history(limit=1, oldest_first=True):
            return await ctx.send(view=box(ui.TextDisplay(f'First message: {message.jump_url}')))
        await ctx.send(view=error('No messages found.'))

    @commands.group(name='thread', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def thread(self, ctx):
        """Create and manage threads."""
        await ctx.send(view=error('Use `thread create`, `close`, `open`, `lock`, `unlock`, `rename`, `add` or `remove`.'))

    @thread.command(name='create')
    @commands.has_permissions(create_public_threads=True)
    @commands.bot_has_permissions(create_public_threads=True)
    async def thread_create(self, ctx, *, name: str = 'New Thread'):
        if not isinstance(ctx.channel, discord.TextChannel):
            return await ctx.send(view=error('Use this command in a text channel.'))
        thread = await ctx.channel.create_thread(name=name[:100], auto_archive_duration=1440, type=discord.ChannelType.public_thread)
        await ctx.send(view=success(f'Thread created: {thread.mention}'))

    async def edit_thread(self, ctx, **changes):
        if not isinstance(ctx.channel, discord.Thread):
            return await ctx.send(view=error('Use this command in a thread.'))
        await ctx.channel.edit(reason=f'Requested by {ctx.author}', **changes)
        await ctx.send(view=success('Thread updated.'))

    @thread.command(name='close')
    @commands.has_permissions(manage_threads=True)
    async def thread_close(self, ctx):
        await self.edit_thread(ctx, archived=True)

    @thread.command(name='open')
    @commands.has_permissions(manage_threads=True)
    async def thread_open(self, ctx):
        await self.edit_thread(ctx, archived=False)

    @thread.command(name='lock')
    @commands.has_permissions(manage_threads=True)
    async def thread_lock(self, ctx):
        await self.edit_thread(ctx, locked=True)

    @thread.command(name='unlock')
    @commands.has_permissions(manage_threads=True)
    async def thread_unlock(self, ctx):
        await self.edit_thread(ctx, locked=False)

    @thread.command(name='rename')
    @commands.has_permissions(manage_threads=True)
    async def thread_rename(self, ctx, *, name: str):
        await self.edit_thread(ctx, name=name[:100])

    @thread.command(name='add')
    @commands.has_permissions(manage_threads=True)
    async def thread_add(self, ctx, member: discord.Member):
        if not isinstance(ctx.channel, discord.Thread):
            return await ctx.send(view=error('Use this command in a thread.'))
        await ctx.channel.add_user(member)
        await ctx.send(view=success(f'Added **{discord.utils.escape_markdown(member.display_name)}**.'))

    @thread.command(name='remove')
    @commands.has_permissions(manage_threads=True)
    async def thread_remove(self, ctx, member: discord.Member):
        if not isinstance(ctx.channel, discord.Thread):
            return await ctx.send(view=error('Use this command in a thread.'))
        await ctx.channel.remove_user(member)
        await ctx.send(view=success(f'Removed **{discord.utils.escape_markdown(member.display_name)}**.'))

    @commands.command(name='archive')
    @commands.guild_only()
    @commands.has_permissions(manage_threads=True)
    async def archive(self, ctx):
        await self.edit_thread(ctx, archived=True)

    @commands.command(name='unarchive')
    @commands.guild_only()
    @commands.has_permissions(manage_threads=True)
    async def unarchive(self, ctx):
        await self.edit_thread(ctx, archived=False)


async def setup(bot):
    await bot.add_cog(InviteThreads(bot))
