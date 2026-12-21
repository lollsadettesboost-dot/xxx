"""Public, curated Liability changes displayed with owned navigation."""
import discord
from discord import ui
from discord.ext import commands

from cogs.help import COMMUNITY_URL
from utils import emojis as E
from utils.ui import ACCENT, sep

# Descriptions are maintained here as user-facing notes. Revision timestamps
# are commit times, rather than claims about a deployment or release date.
CHANGES = (
    {'revision': 'current', 'title': 'Refined command cards', 'timestamp': None,
     'notes': ('Updated member counts, color shades, bot information and role cards.',
               'Added a weather forecast panel and aligned the invite, vote and banner responses.')},
    {'revision': 'e55846a', 'title': 'Information cards and emojis', 'timestamp': 1797876221,
     'notes': ('Updated information cards and interface emojis.',
               'Added paginated server lists, avatar history controls and random Bible verses.')},
    {'revision': '2035960', 'title': 'Capture sessions', 'timestamp': 1797872128,
     'notes': ('Added owner-managed capture sessions with ZIP export.',)},
    {'revision': 'f734c57', 'title': 'White interface emojis', 'timestamp': 1797871433,
     'notes': ('Added white emoji variants while retaining existing references.',)},
    {'revision': '9d710b1', 'title': 'Onboarding and VoiceMaster', 'timestamp': 1797869295,
     'notes': ('Added automatic onboarding and expanded VoiceMaster controls.',)},
)


class ChangelogView(ui.LayoutView):
    def __init__(self, owner_id, index=0, *, avatar=None, expanded=False):
        super().__init__(timeout=600)
        self.owner_id, self.index, self.avatar, self.expanded = owner_id, index, avatar, expanded
        entry = CHANGES[index]
        stamp = entry['timestamp']
        heading = f"### liability — {entry['title']}\n**Revision** `{entry['revision']}`"
        if stamp is not None:
            heading += f'\n**Committed** <t:{stamp}:D> — <t:{stamp}:R>'
        else:
            heading += '\n-# Latest documented change'
        notes = '\n'.join(f'- {item}' for item in entry['notes'])
        choice = ui.Select(placeholder='Browse releases', options=[
            discord.SelectOption(label=f"{item['revision']} · {item['title']}"[:100], value=str(i), default=i == index)
            for i, item in enumerate(CHANGES)
        ])
        choice.callback = self.choose
        older = ui.Button(label='Older', emoji=E.UI_PREVIOUS, style=discord.ButtonStyle.secondary,
                          disabled=index + 1 >= len(CHANGES))
        newer = ui.Button(label='Newer', emoji=E.UI_NEXT, style=discord.ButtonStyle.secondary,
                          disabled=index == 0)
        older.callback, newer.callback = self.older, self.newer
        support = ui.Button(label='Support', url=COMMUNITY_URL, style=discord.ButtonStyle.link)
        header = ui.TextDisplay(heading)
        if avatar:
            header = ui.Section(header, accessory=ui.Thumbnail(media=avatar))
        toggle = ui.Button(emoji=E.UI_COLLAPSE if expanded else E.UI_EXPAND, style=discord.ButtonStyle.secondary)
        toggle.callback = self.toggle
        content = [header, sep(), ui.Section(ui.TextDisplay('**Changes**\n-# View the documented changes'), accessory=toggle)]
        if expanded:
            content.append(ui.TextDisplay(notes))
        content.extend((ui.TextDisplay(f"-# Revision `{entry['revision']}`"),
                        ui.ActionRow(choice), ui.ActionRow(older, newer, support)))
        self.add_item(ui.Container(*content, accent_colour=ACCENT))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    async def change(self, interaction, index):
        if not 0 <= index < len(CHANGES):
            return await interaction.response.send_message('That change is unavailable.', ephemeral=True)
        await interaction.response.edit_message(view=ChangelogView(self.owner_id, index, avatar=self.avatar),
                                                allowed_mentions=discord.AllowedMentions.none())

    async def toggle(self, interaction):
        await interaction.response.edit_message(view=ChangelogView(self.owner_id, self.index, avatar=self.avatar,
                                                                  expanded=not self.expanded),
                                                allowed_mentions=discord.AllowedMentions.none())

    async def choose(self, interaction):
        selection = (interaction.data or {}).get('values', [])
        if (not isinstance(selection, list) or len(selection) != 1 or
                not isinstance(selection[0], str) or not selection[0].isdigit()):
            return await interaction.response.send_message('That change is unavailable.', ephemeral=True)
        await self.change(interaction, int(selection[0]))

    async def older(self, interaction):
        await self.change(interaction, self.index + 1)

    async def newer(self, interaction):
        await self.change(interaction, self.index - 1)


class Changelog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='changelog')
    async def changelog(self, ctx):
        """Browse documented Liability changes."""
        user = getattr(getattr(ctx, 'bot', None), 'user', None)
        avatar = getattr(getattr(user, 'display_avatar', None), 'url', None)
        await ctx.send(view=ChangelogView(ctx.author.id, avatar=str(avatar) if avatar else None),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Changelog(bot))
