"""Interactive statistics for moderation cases recorded by Liability."""
import time

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils import emojis as E
from utils.ui import ACCENT

RANGES = {'7d': ('Last 7 days', 7), '30d': ('Last 30 days', 30),
          '90d': ('Last 90 days', 90), 'all': ('All time', None)}


class StatsRange(ui.Select):
    def __init__(self, view):
        super().__init__(placeholder=f'Range: {RANGES[view.period][0]}', options=[
            discord.SelectOption(label=label, value=key, default=key == view.period)
            for key, (label, _days) in RANGES.items()])

    async def callback(self, interaction):
        view = self.view
        view.period = self.values[0]
        await view.update(interaction)


class StatsModerator(ui.UserSelect):
    def __init__(self):
        super().__init__(placeholder='Look up a moderator', min_values=0, max_values=1)

    async def callback(self, interaction):
        view = self.view
        view.moderator = self.values[0] if self.values else None
        await view.update(interaction)


class StatsActions(ui.Button):
    def __init__(self, opened):
        super().__init__(emoji=E.UI_COLLAPSE if opened else E.UI_EXPAND, style=discord.ButtonStyle.secondary)

    async def callback(self, interaction):
        view = self.view
        view.actions_open = not view.actions_open
        await view.update(interaction)


class ModStatsView(ui.LayoutView):
    def __init__(self, ctx):
        super().__init__(timeout=600)
        self.owner_id = ctx.author.id
        self.guild = ctx.guild
        self.period = '30d'
        self.moderator = None
        self.actions_open = False
        self.message = None

    async def interaction_check(self, interaction):
        if (interaction.user.id != self.owner_id or interaction.guild_id != self.guild.id or
                not getattr(interaction.permissions, 'moderate_members', False)):
            await interaction.response.send_message('This menu is unavailable to you.', ephemeral=True)
            return False
        return True

    async def render(self):
        clauses, args = ['guild_id=?'], [self.guild.id]
        days = RANGES[self.period][1]
        if days:
            clauses.append('created>=?')
            args.append(int(time.time()) - days * 86400)
        if self.moderator:
            clauses.append('moderator_id=?')
            args.append(self.moderator.id)
        condition = ' AND '.join(clauses)
        count, moderators, latest = await db.fetchone(
            f'SELECT COUNT(*), COUNT(DISTINCT moderator_id), MAX(created) FROM moderation_cases WHERE {condition}', *args)
        range_label = RANGES[self.period][0]
        if self.moderator:
            name = discord.utils.escape_mentions(discord.utils.escape_markdown(self.moderator.display_name))
            title = f'Mod stats for [{name}](https://discord.com/users/{self.moderator.id})'
            rows = await db.fetchall(f'SELECT kind, COUNT(*) FROM moderation_cases WHERE {condition} '
                                     'GROUP BY kind ORDER BY COUNT(*) DESC, kind LIMIT 20', *args)
            lines = [f'`{total}` {discord.utils.escape_mentions(discord.utils.escape_markdown(kind))}' for kind, total in rows]
            detail = f'\n-# Last action <t:{latest}:R>' if latest is not None else ''
        else:
            name = discord.utils.escape_mentions(discord.utils.escape_markdown(self.guild.name))
            title = f'Mod stats for @ {name}'
            rows = await db.fetchall(f'SELECT moderator_id, COUNT(*) FROM moderation_cases WHERE {condition} '
                                     'GROUP BY moderator_id ORDER BY COUNT(*) DESC, moderator_id LIMIT 20', *args)
            lines = [f'`{i}` <@{user_id}> · {total} action{"s" if total != 1 else ""}'
                     for i, (user_id, total) in enumerate(rows, 1)]
            if moderators > len(rows):
                lines.append(f'-# Showing {len(rows)} of {moderators} moderators')
            detail = f'\n-# {moderators} moderator{"s" if moderators != 1 else ""}'
        heading = f'-# {title}\n### {count} action{"s" if count != 1 else ""}\n-# {range_label}{detail}\n-# Recorded cases only'
        children = [ui.TextDisplay(heading), ui.Separator(), ui.TextDisplay('\n'.join(lines) or 'Nothing recorded yet')]
        if not self.moderator and count:
            text = '**Actions**'
            if self.actions_open:
                kinds = await db.fetchall(f'SELECT kind, COUNT(*) FROM moderation_cases WHERE {condition} '
                                          'GROUP BY kind ORDER BY COUNT(*) DESC, kind LIMIT 20', *args)
                text += '\n' + '\n'.join(f'`{number}` {discord.utils.escape_mentions(discord.utils.escape_markdown(kind))}'
                                         for kind, number in kinds)
            children.extend((ui.Separator(), ui.Section(ui.TextDisplay(text), accessory=StatsActions(self.actions_open))))
        self.clear_items()
        self.add_item(ui.Container(*children, ui.ActionRow(StatsRange(self)), ui.ActionRow(StatsModerator()),
                                   accent_colour=ACCENT))

    async def update(self, interaction):
        await interaction.response.defer()
        await self.render()
        await interaction.edit_original_response(view=self, allowed_mentions=discord.AllowedMentions.none())

    async def on_timeout(self):
        for child in self.walk_children():
            if isinstance(child, (ui.Select, ui.UserSelect)):
                child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class ModStats(commands.Cog):
    @commands.command(name='modstats')
    @commands.guild_only()
    @commands.has_guild_permissions(moderate_members=True)
    async def modstats(self, ctx):
        """Show recorded moderation actions by period or moderator."""
        view = ModStatsView(ctx)
        await view.render()
        view.message = await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(ModStats())
