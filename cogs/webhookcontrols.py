"""Webhook management with private delivery of webhook URLs."""
import logging

import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.components import confirm_view
from utils.pagination import ResultsView
from utils.ui import box, error, success

moderation_log = logging.getLogger("moderation")


class WebhookControls(commands.Cog):
    @commands.command(name='copycat')
    @commands.guild_only()
    @commands.has_permissions(manage_webhooks=True)
    @commands.bot_has_permissions(manage_webhooks=True)
    async def copycat(self, ctx, user: discord.User, *, text: str):
        """Post a message using a user's display name and avatar."""
        thread = ctx.channel if isinstance(ctx.channel, discord.Thread) else None
        channel = thread.parent if thread else ctx.channel
        if thread and (not isinstance(channel, (discord.TextChannel, discord.ForumChannel)) or not ctx.guild.me or
                       not all(channel.permissions_for(member).manage_webhooks for member in (ctx.author, ctx.guild.me)) or
                       not thread.permissions_for(ctx.guild.me).send_messages_in_threads):
            return await ctx.send(view=error('I cannot send a webhook message in this thread.'), allowed_mentions=discord.AllowedMentions.none())
        try:
            hook = await channel.create_webhook(name='Message', reason=f'Copycat requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not create a temporary webhook. Check permissions and webhook limits.'),
                                  allowed_mentions=discord.AllowedMentions.none())
        sent = cleaned = False
        try:
            await hook.send(view=box(ui.TextDisplay(text[:3500])), username=user.display_name[:80],
                            avatar_url=user.display_avatar.url, allowed_mentions=discord.AllowedMentions.none(), wait=True,
                            **({'thread': thread} if thread else {}))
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
        moderation_log.info('copycat guild=%s channel=%s actor=%s target=%s',
                            ctx.guild.id, ctx.channel.id, ctx.author.id, user.id)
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
        if not ctx.guild.me or not channel.permissions_for(ctx.guild.me).manage_webhooks:
            return await ctx.send(view=error('I need Manage Webhooks in that channel.'))
        try:
            hook = await channel.create_webhook(name=name[:80], reason=f'Requested by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('Discord could not create the webhook. Check the name, permissions and channel limit.'))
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
        channel = ctx.channel
        if not hasattr(channel, 'webhooks'):
            return await ctx.send(view=error('Run this command in a text channel.'))

        async def protected_ids():
            if not db.conn or not await db.fetchone(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notify_targets'"
            ):
                return set()
            return {row[0] for row in await db.fetchall(
                'SELECT webhook_id FROM notify_targets WHERE guild_id=? AND channel_id=?', ctx.guild.id, channel.id)}

        try:
            hooks = await channel.webhooks()
        except discord.HTTPException:
            return await ctx.send(view=error('I could not list the webhooks in this channel.'))
        protected = await protected_ids()
        selected = {hook.id for hook in hooks}
        if not selected - protected:
            return await ctx.send(view=error('There are no webhooks to delete. Hooks used for notifications are protected.'))
        started = False

        async def confirmed(interaction):
            nonlocal started
            if started:
                return await interaction.response.send_message('This deletion has already started.', ephemeral=True)
            if (not ctx.guild.me or not interaction.permissions.manage_webhooks or
                    not channel.permissions_for(interaction.user).manage_webhooks or
                    not channel.permissions_for(ctx.guild.me).manage_webhooks):
                return await interaction.response.send_message('Manage Webhooks is required for both of us.', ephemeral=True)
            started = True
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                current = await channel.webhooks()
                keep = await protected_ids()
            except discord.HTTPException:
                started = False
                return await interaction.followup.send(view=error('Could not retrieve webhooks; none were deleted.'), ephemeral=True)
            deleted = failed = 0
            for hook in current:
                if hook.id not in selected or hook.id in protected or hook.id in keep:
                    continue
                try:
                    await hook.delete(reason=f'Requested by {ctx.author}')
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    failed += 1
                else:
                    deleted += 1
            return await interaction.followup.send(view=success(
                f'Deleted **{deleted}** webhooks. **{failed}** failed. Notification webhooks were preserved.'),
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        question = (f'Delete **{len(selected - protected)}** webhooks in this channel? '
                    f'**{len(selected & protected)}** used by bot notifications will be kept.')
        await ctx.send(view=confirm_view(ctx, question, 'Delete Webhooks', confirmed, 'Webhook deletion cancelled.'),
                       allowed_mentions=discord.AllowedMentions.none())

    @webhook.command(name='list')
    @commands.has_guild_permissions(manage_webhooks=True)
    @commands.bot_has_guild_permissions(manage_webhooks=True)
    async def webhook_list(self, ctx):
        try:
            hooks = await ctx.guild.webhooks()
        except discord.HTTPException:
            return await ctx.send(view=error('I could not list the webhooks.'))
        visible = [hook for hook in hooks if hook.channel and hook.channel.permissions_for(ctx.author).view_channel]
        lines = [f'**{discord.utils.escape_markdown(hook.name or "Unnamed")}** — <#{hook.channel_id}>' for hook in visible]
        await ctx.send(view=ResultsView(ctx, 'Webhooks', '', lines, per_page=10, permission='manage_webhooks'),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(WebhookControls())
