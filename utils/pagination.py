"""Owned, permission-aware pagination for command results."""
import math

import discord
from discord import ui

from utils import emojis as E
from utils.ui import ACCENT


class PageJump(ui.Modal, title='Go to page'):
    page = ui.TextInput(label='Page number', max_length=6)

    def __init__(self, view):
        super().__init__()
        self.paginator = view

    async def on_submit(self, interaction):
        view = self.paginator
        if not await view.allowed(interaction):
            return
        value = self.page.value.strip()
        if not value.isdigit() or not 1 <= int(value) <= view.pages:
            return await interaction.response.send_message(f'Choose a page from 1 to {view.pages}.', ephemeral=True)
        view.page = int(value) - 1
        view.render()
        await interaction.response.edit_message(view=view, allowed_mentions=discord.AllowedMentions.none())


class ResultsView(ui.LayoutView):
    def __init__(self, ctx, title, subtitle, entries, *, per_page=10, permission=None, colour=ACCENT):
        super().__init__(timeout=600)
        self.owner_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.title, self.subtitle, self.entries = title, subtitle, entries
        self.per_page, self.permission, self.colour = per_page, permission, colour
        self.page = 0
        self.pages = max(1, math.ceil(len(entries) / per_page))
        self.render()

    async def allowed(self, interaction):
        if (interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id or
                (self.permission and not getattr(interaction.permissions, self.permission, False))):
            await interaction.response.send_message('This menu is unavailable to you.', ephemeral=True)
            return False
        return True

    async def interaction_check(self, interaction):
        return await self.allowed(interaction)

    def render(self):
        self.clear_items()
        first = self.page * self.per_page
        text = '\n'.join(self.entries[first:first + self.per_page]) or 'No entries.'
        prev = ui.Button(emoji=E.UI_PREVIOUS, style=discord.ButtonStyle.secondary, disabled=self.page == 0)
        nxt = ui.Button(emoji=E.UI_NEXT, style=discord.ButtonStyle.secondary, disabled=self.page + 1 >= self.pages)
        jump = ui.Button(label='Page', style=discord.ButtonStyle.secondary, disabled=self.pages == 1)
        close = ui.Button(emoji=E.UI_CLOSE, style=discord.ButtonStyle.danger)

        async def move(interaction, step):
            self.page = max(0, min(self.page + step, self.pages - 1))
            self.render()
            await interaction.response.edit_message(view=self, allowed_mentions=discord.AllowedMentions.none())

        async def previous(interaction):
            await move(interaction, -1)

        async def following(interaction):
            await move(interaction, 1)

        async def go(interaction):
            await interaction.response.send_modal(PageJump(self))

        async def dismiss(interaction):
            await interaction.response.defer()
            await interaction.message.delete()

        prev.callback, nxt.callback, jump.callback, close.callback = previous, following, go, dismiss
        self.add_item(ui.Container(ui.TextDisplay(f'### {self.title}\n{self.subtitle}'), ui.Separator(),
                                   ui.TextDisplay(text), ui.Separator(),
                                   ui.TextDisplay(f'-# Page {self.page + 1}/{self.pages}'),
                                   ui.ActionRow(prev, nxt, jump, close), accent_colour=self.colour))
