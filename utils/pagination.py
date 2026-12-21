"""Owned, permission-aware pagination for command results."""
import math

import discord
from discord import ui

from utils import emojis as E
from utils.ui import ACCENT


class PageJump(ui.Modal, title='Jump to page'):
    def __init__(self, *, page, pages, allowed, change_page, search_items):
        super().__init__()
        self.pages = pages
        self.allowed = allowed
        self.change_page = change_page
        self.search_items = search_items
        indices = list(range(min(pages, 25)))
        if page not in indices:
            indices[-1] = page
        self.page = ui.Select(required=False, placeholder='Choose a page', options=[
            discord.SelectOption(label=f'Page {index + 1}', value=str(index), default=index == page)
            for index in indices
        ])
        self.search = ui.TextInput(required=False, placeholder='Page number or search text', max_length=100)
        self.add_item(ui.Label(text='Choose a page', component=self.page))
        self.add_item(ui.Label(text='Search for', component=self.search))

    async def on_submit(self, interaction):
        if not await self.allowed(interaction):
            return
        query = (self.search.value or '').strip()
        if query:
            if query.isdigit() and 1 <= int(query) <= self.pages:
                target = int(query) - 1
            elif not query.isdigit():
                target = next((i for i, text in enumerate(self.search_items) if query.casefold() in text.casefold()), None)
            else:
                target = None
        else:
            target = int(self.page.values[0]) if self.page.values else None
        if target is None or not 0 <= target < self.pages:
            return await interaction.response.send_message(f'Choose a page from 1 to {self.pages} or enter matching text.', ephemeral=True)
        await self.change_page(interaction, target)


class ResultsView(ui.LayoutView):
    def __init__(self, ctx, title, subtitle, entries, *, per_page=10, permission=None, colour=ACCENT,
                 single_page_controls=True, header=None, thumbnail=None):
        super().__init__(timeout=600)
        self.owner_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.title, self.subtitle, self.entries = title, subtitle, entries
        self.header, self.thumbnail = header, thumbnail
        self.per_page, self.permission, self.colour = per_page, permission, colour
        self.single_page_controls = single_page_controls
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
        jump = ui.Button(emoji=E.UI_PAGE_JUMP, style=discord.ButtonStyle.secondary, disabled=self.pages == 1)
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
            async def change_page(submission, target):
                self.page = target
                self.render()
                await submission.response.edit_message(view=self, allowed_mentions=discord.AllowedMentions.none())

            page_text = ['\n'.join(self.entries[i:i + self.per_page])
                         for i in range(0, len(self.entries), self.per_page)] or ['']
            await interaction.response.send_modal(PageJump(page=self.page, pages=self.pages, allowed=self.allowed,
                                                           change_page=change_page, search_items=page_text))

        async def dismiss(interaction):
            await interaction.response.defer()
            await interaction.message.delete()

        prev.callback, nxt.callback, jump.callback, close.callback = previous, following, go, dismiss
        heading = ui.TextDisplay(self.header or f'### {self.title}\n{self.subtitle}')
        if self.thumbnail:
            heading = ui.Section(heading, accessory=ui.Thumbnail(media=self.thumbnail))
        children = [heading, ui.Separator(), ui.TextDisplay(text)]
        if self.pages > 1 or self.single_page_controls:
            children.extend((ui.Separator(), ui.TextDisplay(f'-# Page {self.page + 1}/{self.pages}'),
                             ui.ActionRow(prev, nxt, jump, close)))
        self.add_item(ui.Container(*children, accent_colour=self.colour))
