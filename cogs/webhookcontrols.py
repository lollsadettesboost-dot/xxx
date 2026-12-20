"""Webhook management with private delivery of webhook URLs."""
import discord
from discord import ui
from discord.ext import commands
from utils.ui import box, error, success


class WebhookControls(commands.Cog):
    @commands.command(name='copycat')
    @commands.guild_only()
    @commands.has_permissions(manage_webhooks=True)
    @commands.bot_has_permissions(manage_webhooks=True)
    async def copycat(self, ctx, user: discord.User, *, text: str):
        """Post a message using a user's display name and avatar."""
        hook = await ctx.channel.create_webhook(name='Message', reason=f'Copycat requested by {ctx.author}')
        sent = cleaned = False
        try:
            await hook.send(view=box(ui.TextDisplay(text[:3500])), username=user.display_name[:80],
                            avatar_url=user.display_avatar.url, allowed_mentions=discord.AllowedMentions.none(), wait=True)
            sent = True
        except discord.HTTPException:
            pass
        finally:
            try:
                await hook.delete(reason='Temporary webhook cleanup')
                cleaned = True
            except discord.HTTPException:
                pass
        if not sent:
            message = 'I could not send the webhook message.'
            if not cleaned:
                message += ' The temporary webhook could not be removed; delete it in channel settings.'
            return await ctx.send(view=error(message))
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
        if not cleaned:
            await ctx.send(view=error('The temporary webhook could not be removed; delete it in channel settings.'))

    @commands.group(name='webhook', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(manage_webhooks=True)
    async def webhook(self, ctx):
        """Create, delete or list server webhooks."""
        await ctx.send(view=error('Use `webhook create`, `webhook delete` or `webhook list`.'))

    @webhook.command(name='create')
    @commands.has_guild_permissions(manage_webhooks=True)
    @commands.bot_has_guild_permissions(manage_webhooks=True)
    async def webhook_create(self, ctx, name: str, channel: discord.TextChannel = None):
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel):
            return await ctx.send(view=error('Choose a text channel.'))
        if not channel.permissions_for(ctx.author).manage_webhooks:
            return await ctx.send(view=error('You need Manage Webhooks in that channel.'))
        hook = await channel.create_webhook(name=name[:80], reason=f'Requested by {ctx.author}')
        try:
            await ctx.author.send(f'Webhook URL (keep private): {hook.url}', allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            try:
                await hook.delete(reason='Could not deliver URL privately')
            except discord.HTTPException:
                return await ctx.send(view=error('I could not DM the URL or remove the new webhook. Delete it in channel settings.'))
            return await ctx.send(view=error('I could not DM the URL, so the new webhook was removed.'))
        await ctx.send(view=success('Webhook created. Its URL was sent by DM.'))

    @webhook.command(name='delete')
    @commands.has_permissions(manage_webhooks=True)
    @commands.bot_has_permissions(manage_webhooks=True)
    async def webhook_delete(self, ctx):
        hooks = await ctx.channel.webhooks()
        count = 0
        for hook in hooks:
            try:
                await hook.delete(reason=f'Requested by {ctx.author}')
                count += 1
            except discord.HTTPException:
                pass
        await ctx.send(view=success(f'Deleted **{count}** of **{len(hooks)}** webhooks in this channel.'))

    @webhook.command(name='list')
    @commands.has_guild_permissions(manage_webhooks=True)
    @commands.bot_has_guild_permissions(manage_webhooks=True)
    async def webhook_list(self, ctx):
        hooks = await ctx.guild.webhooks()
        visible = [hook for hook in hooks if hook.channel and hook.channel.permissions_for(ctx.author).view_channel]
        lines = [f'**{discord.utils.escape_markdown(hook.name or "Unnamed")}** — <#{hook.channel_id}>' for hook in visible[:40]]
        await ctx.send(view=box(ui.TextDisplay('### Webhooks\n' + ('\n'.join(lines) or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(WebhookControls())
