import discord
from discord import ui
from discord.ext import commands
from utils import emojis as E
from utils.catalog import CATEGORIES, PAGE_TITLE
from utils.ui import sep, INVITE_URL, WHITE, ACCENT
HELP_HINT = "-# Use **`help (command)`** for details about a specific command."


class CategorySelect(ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label=name, description=desc[:100], emoji=E.CATEGORY.get(name), value=name)
            for name, (desc, _page, _g) in CATEGORIES.items()
        ]
        super().__init__(placeholder="Select a category...", options=options)

    async def callback(self, interaction: discord.Interaction):
        view = category_view(self.values[0])
        # Category page (ephemeral) ke andar se select kiya -> usi message ko update karo (original jaisa).
        # Main help panel se select kiya -> pehli baar ek ephemeral page kholo.
        if interaction.message and interaction.message.flags.ephemeral:
            await interaction.response.edit_message(view=view)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)


def select_row():
    row = ui.ActionRow()
    row.add_item(CategorySelect())
    return row


def footer():
    return ui.TextDisplay(HELP_HINT)


def category_view(name: str) -> ui.LayoutView:
    _, page_desc, groups = CATEGORIES[name]
    children = [ui.TextDisplay(f"## {E.CATEGORY.get(name, '')} {PAGE_TITLE.get(name, name)}\n-# {page_desc}"), sep()]
    for group, cmds in groups.items():
        notes = [c[1:] for c in cmds if c.startswith("!")]
        codes = " ".join(f"`{c}`" for c in cmds if not c.startswith("!"))
        children.append(ui.TextDisplay(f"__**{group}**__\n{codes}" + "".join(f"\n{n}" for n in notes)))
    children += [sep(), select_row(), footer()]
    view = ui.LayoutView(timeout=600)
    view.add_item(ui.Container(*children, accent_colour=ACCENT))
    return view


def main_panel(bot: commands.Bot) -> ui.LayoutView:
    view = ui.LayoutView(timeout=600)
    view.add_item(ui.Container(
        ui.Section(
            ui.TextDisplay(f"## {E.HELP} Help Panel\n> -# Select a category from the dropdown menu below to explore my commands."),
            accessory=ui.Thumbnail(media=bot.user.display_avatar.url),
        ),
        sep(),
        select_row(),
        sep(),
        ui.Section(
            ui.TextDisplay(HELP_HINT),
            accessory=ui.Button(label="Invite", url=INVITE_URL, style=discord.ButtonStyle.link),
        ),
        accent_colour=ACCENT,
    ))
    return view


def command_embed(ctx, cmd: commands.Command) -> discord.Embed:
    """Same layout as the tempban help embed in the video."""
    e = discord.Embed(color=WHITE, title=f"Command: {cmd.qualified_name}",
                      description=f"> {cmd.help or cmd.description or 'No description.'}")
    e.set_author(name=ctx.author.name, icon_url=ctx.author.display_avatar.url)
    e.add_field(name="Aliases", value=" ".join(f"`{a}`" for a in [cmd.name, *cmd.aliases]), inline=False)
    params = ", ".join(cmd.clean_params) or "None"
    e.add_field(name="Parameters", value=params, inline=False)
    e.add_field(name="Information", value=cmd.extras.get("perm", "None"), inline=False)
    usage = cmd.extras.get("usage") or f"{cmd.qualified_name} {cmd.signature}".strip()
    e.add_field(name="Usage", value=f"```\nSyntax: {usage}\n```", inline=False)
    return e


async def show_usage(ctx):
    """Command ka "Command: ..." help embed bhejo - jab argument missing/galat ho (manual checks ke liye)."""
    return await ctx.send(embed=command_embed(ctx, ctx.command))


class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="help", description="Explore everything I can do")
    async def help(self, ctx: commands.Context, *, command: str | None = None):
        """Shows the help panel or details about a command."""
        if not command:
            return await ctx.send(view=main_panel(self.bot))
        cmd = self.bot.get_command(command.lower())
        if cmd is None:
            return await ctx.send(f"{E.CROSS} | No command named `{command}` found.")
        await ctx.send(embed=command_embed(ctx, cmd))


async def setup(bot):
    await bot.add_cog(Help(bot))
