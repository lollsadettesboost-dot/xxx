"""Additional channel management commands."""
import re
import time

import discord
from discord.ext import commands
from discord import ui

from utils.ui import box, error, success


class NukeConfirm(ui.LayoutView):
    def __init__(self, ctx, on_confirm):
        super().__init__(timeout=600)
        self.owner_id, self.guild_id = ctx.author.id, ctx.guild.id
        self.message = None
        self.confirm = ui.Button(label='Nuke', style=discord.ButtonStyle.danger)
        self.cancel = ui.Button(label='Cancel', style=discord.ButtonStyle.secondary)
        self.confirm.callback = on_confirm
        self.cancel.callback = self.cancelled
        expiry = int(time.time()) + 600
        self.add_item(ui.Container(
            ui.TextDisplay('### Are you sure?\nAre you sure that you want to **nuke this channel**?\n'
                           '-# The channel will be replaced and its message history deleted.'),
            ui.Separator(), ui.ActionRow(self.confirm, self.cancel),
            ui.TextDisplay(f'-# Closes <t:{expiry}:R>'), accent_colour=0xED4245))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    async def cancelled(self, interaction):
        self.stop()
        await interaction.response.edit_message(view=box(ui.TextDisplay('Channel replacement cancelled.')))

    async def on_timeout(self):
        self.confirm.disabled = self.cancel.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class ChannelCommands(commands.Cog):
    @commands.command(name='channelcreate', extras={'perm': 'Manage Channels', 'usage': 'channelcreate <name> [text|voice]'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def channelcreate(self, ctx, name: str, kind: str = 'text'):
        """Create a text or voice channel."""
        if kind.lower() not in ('text', 'voice'):
            return await ctx.send(view=error('Choose text or voice.'))
        try:
            create = ctx.guild.create_voice_channel if kind.lower() == 'voice' else ctx.guild.create_text_channel
            channel = await create(name[:100], reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not create that channel.'))
        await ctx.send(view=success(f'Created {channel.mention}.'))

    @commands.command(name='categorycreate', extras={'perm': 'Manage Channels', 'usage': 'categorycreate <name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_channels=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def categorycreate(self, ctx, *, name: str):
        """Create a channel category."""
        try:
            category = await ctx.guild.create_category(name[:100], reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not create that category.'))
        await ctx.send(view=success(f'Created **{discord.utils.escape_markdown(category.name)}**.'))

    @commands.command(name='channeldelete', extras={'perm': 'Manage Channels', 'usage': 'channeldelete [channel]'})
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def channeldelete(self, ctx, channel: discord.abc.GuildChannel = None):
        """Delete a channel."""
        channel = channel or ctx.channel
        if not channel.permissions_for(ctx.author).manage_channels or not channel.permissions_for(ctx.guild.me).manage_channels:
            return await ctx.send(view=error('Manage Channels is required in that channel.'))
        try:
            await channel.delete(reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not delete that channel.'))
        if channel.id != ctx.channel.id:
            await ctx.send(view=success(f'Deleted **{discord.utils.escape_markdown(channel.name)}**.'))

    @commands.command(name='channelclone', extras={'perm': 'Manage Channels', 'usage': 'channelclone [channel]'})
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def channelclone(self, ctx, channel: discord.abc.GuildChannel = None):
        """Clone a channel and its permissions."""
        channel = channel or ctx.channel
        if not channel.permissions_for(ctx.author).manage_channels or not channel.permissions_for(ctx.guild.me).manage_channels:
            return await ctx.send(view=error('Manage Channels is required in that channel.'))
        try:
            clone = await channel.clone(reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not clone that channel.'))
        await ctx.send(view=success(f'Cloned {clone.mention}.'))

    @commands.command(name='topic', extras={'perm': 'Manage Channels', 'usage': 'topic [text|--clear]'})
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def topic(self, ctx, *, text: str = None):
        """Show, set or clear the current channel topic with --clear."""
        if not isinstance(ctx.channel, discord.TextChannel):
            return await ctx.send(view=error('This channel does not have a topic.'))
        if text is None:
            if not ctx.channel.topic:
                return await ctx.send(view=error(f"{ctx.channel.mention} doesn't have a topic!"),
                                      allowed_mentions=discord.AllowedMentions.none())
            topic = discord.utils.escape_mentions(ctx.channel.topic[:1024])
            return await ctx.send(view=box(ui.TextDisplay(f'### {ctx.channel.mention}\n{topic}')),
                                  allowed_mentions=discord.AllowedMentions.none())
        clear = text.strip() == '--clear'
        try:
            await ctx.channel.edit(topic=None if clear else text[:1024], reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not update that topic.'))
        await ctx.send(view=success('Channel topic cleared.' if clear else 'Channel topic updated.'))

    @commands.command(name='rename', extras={'perm': 'Manage Channels', 'usage': 'rename [channel] <name>'})
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def rename(self, ctx, first: str, *, rest: str = ''):
        """Rename the current channel or a mentioned channel."""
        match = re.fullmatch(r'<#(\d+)>', first)
        channel = ctx.guild.get_channel(int(match.group(1))) if match else ctx.channel
        if not channel:
            return await ctx.send(view=error('Channel not found.'))
        if not channel.permissions_for(ctx.author).manage_channels or not channel.permissions_for(ctx.guild.me).manage_channels:
            return await ctx.send(view=error('Manage Channels is required in that channel.'))
        name = rest if match else ' '.join((first, rest)).strip()
        name = '-'.join(name.lower().split())[:100]
        if not name:
            return await ctx.send(view=error('Enter a channel name.'))
        try:
            await channel.edit(name=name, reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not rename that channel.'))
        await ctx.send(view=success(f'Renamed channel to **{discord.utils.escape_markdown(name)}**.'))

    @commands.command(name='nuke', extras={'perm': 'Manage Channels'})
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.bot_has_permissions(manage_channels=True)
    async def nuke(self, ctx):
        """Confirm before replacing this channel with a clone."""
        channel = ctx.channel
        started = False

        async def confirm(interaction):
            nonlocal started
            if started:
                return await interaction.response.send_message('This request is already running.', ephemeral=True)
            if not channel.permissions_for(interaction.user).manage_channels:
                return await interaction.response.send_message('Manage Channels is required.', ephemeral=True)
            started = True
            await interaction.response.defer(ephemeral=True)
            try:
                clone = await channel.clone(reason=f'Requested by {interaction.user}')
            except discord.HTTPException:
                return await interaction.followup.send('I could not clone the channel.', ephemeral=True)
            try:
                await clone.edit(position=channel.position, reason=f'Requested by {interaction.user}')
                await channel.delete(reason=f'Requested by {interaction.user}')
            except discord.HTTPException:
                try:
                    await clone.delete(reason='Rolling back a failed channel replacement')
                except discord.HTTPException:
                    return await interaction.followup.send('The original remains; I could not remove the clone.', ephemeral=True)
                return await interaction.followup.send('I could not replace the channel; the original remains.', ephemeral=True)
            try:
                await clone.send(view=success('Channel replaced.'))
            except discord.HTTPException:
                pass

        view = NukeConfirm(ctx, confirm)
        view.message = await ctx.send(view=view)


async def setup(bot):
    await bot.add_cog(ChannelCommands())
