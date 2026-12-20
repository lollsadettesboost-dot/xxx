"""Interactive channel distribution with a preview and optional exclusions."""
import math
import re
import logging

import discord
from discord import ui
from discord.ext import commands
from utils.components import TextModal
from utils.ui import ACCENT, box, error


def natural_key(name):
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold()) for part in re.split(r'(\d+)', name))


def batches_for(channels, names, immune, alphabetic):
    channels = [ch for ch in channels if ch.type != discord.ChannelType.category and ch.category_id not in immune]
    channels.sort(key=(lambda ch: natural_key(ch.name)) if alphabetic else (lambda ch: ch.position))
    if alphabetic:
        size = math.ceil(len(channels) / len(names)) if names else 0
        return [channels[index * size:(index + 1) * size] for index in range(len(names))]
    base, extra = divmod(len(channels), len(names)) if names else (0, 0)
    batches, offset = [], 0
    for index in range(len(names)):
        size = base + (index < extra)
        batches.append(channels[offset:offset + size])
        offset += size
    return batches


class OrganizePanel(ui.LayoutView):
    def __init__(self, cog, ctx, alphabetic):
        super().__init__(timeout=600)
        self.cog, self.author_id, self.guild_id = cog, ctx.author.id, ctx.guild.id
        self.alphabetic = alphabetic
        self.names = []
        self.immune = set()
        self.busy = False
        self.render()

    async def authorized(self, interaction):
        if interaction.user.id != self.author_id or not interaction.guild or interaction.guild.id != self.guild_id:
            await interaction.response.send_message('This panel belongs to someone else.', ephemeral=True)
            return False
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message('Administrator permission is required.', ephemeral=True)
            return False
        return True

    def render(self):
        self.clear_items()
        mode = 'Channel Separator' if self.alphabetic else 'Category Sorter'
        label = ', '.join(discord.utils.escape_markdown(name) for name in self.names) or 'Not set'
        text = f'### {mode}\n**Categories:** {label}\n**Excluded categories:** {len(self.immune)}\n-# Preview first; Run moves channels without syncing permissions.'
        names = ui.Button(label='Set Category Names', style=discord.ButtonStyle.primary)
        names.callback = self.set_names
        preview = ui.Button(label='Preview', style=discord.ButtonStyle.secondary)
        preview.callback = self.preview
        run = ui.Button(label='Run', style=discord.ButtonStyle.success)
        run.callback = self.run
        cancel = ui.Button(label='Cancel', style=discord.ButtonStyle.danger)
        cancel.callback = self.cancel
        row = ui.ActionRow()
        for button in (names, preview, run, cancel):
            row.add_item(button)
        items = [ui.TextDisplay(text), row]
        if not self.alphabetic:
            select = ui.ChannelSelect(placeholder='Categories to leave untouched', channel_types=[discord.ChannelType.category], min_values=0, max_values=25)
            select.callback = self.select_immune
            select_row = ui.ActionRow()
            select_row.add_item(select)
            items.append(select_row)
        self.add_item(ui.Container(*items, accent_colour=ACCENT))

    async def set_names(self, interaction):
        if not await self.authorized(interaction):
            return
        if self.busy:
            return await interaction.response.send_message('Organization is already running.', ephemeral=True)
        maximum = 20 if self.alphabetic else 5
        async def submit(modal_interaction, values):
            if not await self.authorized(modal_interaction):
                return
            if self.busy:
                return await modal_interaction.response.send_message('Organization is already running.', ephemeral=True)
            names = [name.strip() for name in values[0].split('|') if name.strip()]
            if not 2 <= len(names) <= maximum or any(len(name) > 100 for name in names) or len({name.casefold() for name in names}) != len(names):
                return await modal_interaction.response.send_message(f'Choose 2–{maximum} unique names, separated by `|`, each at most 100 characters.', ephemeral=True)
            self.names = names
            self.render()
            await modal_interaction.response.edit_message(view=self)
        await interaction.response.send_modal(TextModal('Category Names', [('Names separated by |', ' | '.join(self.names), True, True, 'General | Games | Music', 2000)], submit))

    async def select_immune(self, interaction):
        if not await self.authorized(interaction):
            return
        if self.busy:
            return await interaction.response.send_message('Organization is already running.', ephemeral=True)
        valid = {category.id for category in interaction.guild.categories}
        self.immune = {int(value) for value in (interaction.data or {}).get('values', []) if value.isdigit() and int(value) in valid}
        self.render()
        await interaction.response.edit_message(view=self)

    async def preview(self, interaction):
        if not await self.authorized(interaction):
            return
        if self.busy:
            return await interaction.response.send_message('Organization is already running.', ephemeral=True)
        if len(self.names) < 2:
            return await interaction.response.send_message('Set category names first.', ephemeral=True)
        batches = batches_for(interaction.guild.channels, self.names, self.immune, self.alphabetic)
        lines = [f'**{discord.utils.escape_markdown(name)}:** {len(batch)} channels' for name, batch in zip(self.names, batches)]
        await interaction.response.send_message(view=box(ui.TextDisplay('### Preview\n' + '\n'.join(lines))), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def cancel(self, interaction):
        if not await self.authorized(interaction):
            return
        if self.busy:
            return await interaction.response.send_message('Organization is already running.', ephemeral=True)
        self.stop()
        await interaction.response.edit_message(view=box(ui.TextDisplay('Channel organization cancelled.')))

    async def run(self, interaction):
        if not await self.authorized(interaction):
            return
        if self.busy or self.guild_id in self.cog.running:
            return await interaction.response.send_message('An organization task is already running.', ephemeral=True)
        if len(self.names) < 2:
            return await interaction.response.send_message('Set category names first.', ephemeral=True)
        if not interaction.guild.me.guild_permissions.manage_channels:
            return await interaction.response.send_message('I need Manage Channels.', ephemeral=True)
        self.busy = True
        self.cog.running.add(self.guild_id)
        try:
            await interaction.response.edit_message(view=box(ui.TextDisplay('Organizing channels…')))
            changed, failed = await self.cog.organize(interaction.guild, self.names, self.immune, self.alphabetic)
            await interaction.message.edit(view=box(ui.TextDisplay(f'### Organization Complete\n**{changed}** channels moved · **{failed}** failed.')))
        except Exception:
            logging.exception('Channel organization failed')
            try:
                await interaction.message.edit(view=box(ui.TextDisplay('Channel organization stopped because of an error. Some channels may already have moved.')))
            except discord.HTTPException:
                pass
        finally:
            self.cog.running.discard(self.guild_id)
            self.stop()


class CategoryOrganizer(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.running = set()

    async def organize(self, guild, names, immune, alphabetic):
        channels = list(guild.channels)
        batches = batches_for(channels, names, immune, alphabetic)
        categories = [channel for channel in channels if channel.type == discord.ChannelType.category and channel.id not in immune]
        occupancy = {category.id: sum(ch.category_id == category.id for ch in channels if ch.type != discord.ChannelType.category) for category in categories}
        changed = failed = 0
        for name, batch in zip(names, batches):
            category = next((cat for cat in categories if cat.name == name), None)
            if not category:
                try:
                    category = await guild.create_category(name, reason='Channel organization')
                except discord.HTTPException:
                    failed += len(batch)
                    continue
                categories.append(category)
                occupancy[category.id] = 0
            overflow = 2
            position = 0
            for channel in batch:
                if channel.category_id != category.id and occupancy[category.id] >= 50:
                    try:
                        category = await guild.create_category(f'{name[:96]} {overflow}', reason='Channel organization overflow')
                    except discord.HTTPException:
                        failed += 1
                        continue
                    categories.append(category)
                    occupancy[category.id] = 0
                    overflow += 1
                    position = 0
                old_id = channel.category_id
                try:
                    await channel.edit(category=category, position=position, sync_permissions=False, reason='Channel organization')
                    changed += 1
                    position += 1
                    if old_id != category.id:
                        if old_id in occupancy:
                            occupancy[old_id] = max(0, occupancy[old_id] - 1)
                        occupancy[category.id] += 1
                except discord.HTTPException:
                    failed += 1
        return changed, failed

    @commands.command(name='separate')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def separate(self, ctx):
        """Preview and distribute channels alphabetically across categories."""
        await ctx.send(view=OrganizePanel(self, ctx, True))

    @commands.command(name='sortcategory')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def sortcategory(self, ctx):
        """Distribute channels by position, excluding selected categories."""
        await ctx.send(view=OrganizePanel(self, ctx, False))


async def setup(bot):
    await bot.add_cog(CategoryOrganizer(bot))
