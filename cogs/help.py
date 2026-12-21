import re
import discord
from discord import ui
from discord.ext import commands

from utils import emojis as E
from utils.banners import banner
from utils.catalog import CATEGORIES
from utils.ui import ACCENT, INVITE_URL, sep
from utils.pagination import PageJump


HELP_ACCENT = ACCENT
DESCRIPTION = "Experience the ultimate Discord bot designed for seamless management and community engagement."
COMMUNITY_URL = 'https://discord.gg/sensual'
CATEGORY_ICONS = {
    'General': 'UI_HOME', 'Information': 'UI_INFORMATION',
    'Moderation': 'UI_MODERATION', 'Server': 'UI_SERVER', 'Utility': 'UI_UTILITY',
    'Socials': 'UI_SOCIALS', 'Last.fm': None, 'Security': 'UI_SECURITY',
    'Fun': 'UI_FUN', 'Economy': 'UI_ECONOMY', 'Voice': 'UI_VOICE',
    'Manipulation': 'UI_MANIPULATION', 'Music': 'UI_MUSIC',
}
SOURCE_CATEGORY = {
    'Security': 'Security', 'Moderation': 'Moderation', 'Music': 'Music',
    'LastFm': 'Last.fm', 'Voicemaster': 'Voice', 'Roleplay': 'Fun',
    'Fun & Games': 'Fun', 'Image & Meme Tools': 'Manipulation',
    'Misc': 'Utility', 'Utility': 'Utility',
}
SOCIAL_COMMANDS = {'instagram', 'tiktok', 'twitter', 'twitch', 'youtube', 'pinterest', 'soundcloud'}


def _category_icon(name):
    slot = CATEGORY_ICONS[name]
    return getattr(E, slot) if slot else E.CATEGORY.get('LastFm', '🎧')


def _target_category(source, group, root):
    if root.name in SOCIAL_COMMANDS:
        return 'Socials'
    if source == 'Misc' and group == 'Economy':
        return 'Economy'
    if source == 'Utility' and group in {'Server & Member Info', 'Extra Lookup', 'More Information',
                                         'Server Extras', 'Profiles & Avatars'}:
        return 'Information'
    if source == 'Utility' and group == 'Bot Info & Support':
        return 'General'
    return SOURCE_CATEGORY.get(source, 'Server')


def _prefix(ctx):
    return getattr(ctx, 'clean_prefix', None) or getattr(ctx, 'prefix', None) or ','


def _root(command):
    return command.root_parent or command


def _visible(command):
    return not command.hidden and not any(parent.hidden for parent in command.parents)


def command_categories(bot):
    """Group registered commands by their existing catalog, including uncatalogued commands."""
    categories = {name: [] for name in CATEGORY_ICONS}
    roots = {cmd.name: cmd for cmd in bot.commands if _visible(cmd)}
    assigned = set()
    for category, (_, _, groups) in CATEGORIES.items():
        for group, entries in groups.items():
            for entry in entries:
                if entry.startswith('!'):
                    continue
                command = bot.get_command(entry)
                if command is None:
                    continue
                root = _root(command)
                if root.name in roots and root.name not in assigned:
                    categories[_target_category(category, group, root)].append(root)
                    assigned.add(root.name)
    categories['Utility'].extend(cmd for name, cmd in roots.items() if name not in assigned)
    for entries in categories.values():
        entries.sort(key=lambda cmd: cmd.name.casefold())
    return categories


def _count(commands_):
    return sum(1 + sum(1 for child in cmd.walk_commands() if _visible(child))
               if isinstance(cmd, commands.Group) else 1 for cmd in commands_)


def _usage(ctx, cmd):
    usage = cmd.extras.get('usage')
    if not usage and isinstance(cmd, commands.Group):
        names = sorted(child.name for child in cmd.commands if _visible(child))
        if names:
            usage = f'{cmd.qualified_name} ({" | ".join(names)})'
    usage = usage or f'{cmd.qualified_name} {cmd.signature}'.strip()
    return f'{_prefix(ctx)}{usage}'


def _brief_usage(ctx, cmd):
    """Keep the usage card compact while the details show the full syntax."""
    usage = _usage(ctx, cmd).replace('`', '')
    usage = re.sub(r'<[@#]?([A-Za-z_][A-Za-z0-9_ -]*)>', r'(\1)', usage)
    if cmd.extras.get('flags'):
        usage = re.sub(r'\s*\[--[^\]]+\]', '', usage).rstrip() + ' [--flags]'
    return usage[:1000]


def _example(ctx, cmd):
    example = cmd.extras.get('example')
    if example:
        return f'{_prefix(ctx)}{example}'
    values = []
    for param in cmd.clean_params.values():
        if not param.required:
            continue
        name = param.name.lower()
        if any(word in name for word in ('member', 'user', 'target')):
            values.append('@user')
        elif 'channel' in name:
            values.append('#channel')
        elif 'role' in name:
            values.append('@role')
        elif any(word in name for word in ('amount', 'count', 'number')):
            values.append('1')
        else:
            values.append('some text')
    return ' '.join([f'{_prefix(ctx)}{cmd.qualified_name}', *values])


def _thumbnail(bot):
    user = getattr(bot, 'user', None)
    avatar = getattr(user, 'display_avatar', None)
    return ui.Thumbnail(media=str(avatar.url)) if avatar else None


def _section(text, bot):
    thumbnail = _thumbnail(bot)
    if thumbnail:
        return ui.Section(ui.TextDisplay(text), accessory=thumbnail)
    return ui.TextDisplay(text)


def _intro():
    return [banner('help'), ui.TextDisplay(f'## liability\n{DESCRIPTION}\n-# Developed by [l]({COMMUNITY_URL})')]


def _links():
    return ui.TextDisplay(f'-# [Support]({COMMUNITY_URL}) · [Invite]({INVITE_URL})')


class OwnedHelpView(ui.LayoutView):
    def __init__(self, ctx):
        super().__init__(timeout=600)
        self.owner_id = getattr(ctx.author, 'id', None)

    async def interaction_check(self, interaction):
        if self.owner_id is not None and interaction.user.id != self.owner_id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True


class CategorySelect(ui.Select):
    def __init__(self, ctx, selected='Home'):
        self.ctx = ctx
        categories = command_categories(ctx.bot)
        options = [discord.SelectOption(label='Home', description='Back to the overview', value='Home',
                                        emoji=E.UI_GRID, default=selected == 'Home')]
        options.extend(discord.SelectOption(
            label=name, description=f'{_count(entries):,} commands',
            emoji=_category_icon(name), value=name, default=selected == name,
        ) for name, entries in categories.items())
        super().__init__(placeholder=selected, options=options)

    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]
        view = main_panel(self.ctx) if selected == 'Home' else category_view(self.ctx, selected)
        if interaction.message and interaction.message.flags.ephemeral:
            await interaction.response.edit_message(view=view)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)


def select_row(ctx, selected='Home'):
    return ui.ActionRow(CategorySelect(ctx, selected))


def _category_pages(entries):
    pages = ['']
    for command in entries:
        item = f'`{command.name}`'
        if len(pages[-1]) + len(item) + 1 > 1400:
            pages.append('')
        pages[-1] = f'{pages[-1]} {item}'.strip()
    return pages


class CategoryPageButton(ui.Button):
    def __init__(self, ctx, category, page, step, total):
        super().__init__(emoji=E.UI_PREVIOUS if step < 0 else E.UI_NEXT, style=discord.ButtonStyle.secondary,
                         disabled=page + step < 0 or page + step >= total)
        self.ctx, self.category, self.page = ctx, category, page + step

    async def callback(self, interaction):
        await interaction.response.edit_message(view=category_view(self.ctx, self.category, self.page))


def category_view(ctx, name, page=0):
    entries = command_categories(ctx.bot)[name]
    pages = _category_pages(entries)
    page = max(0, min(page, len(pages) - 1))
    icon = _category_icon(name)
    children = [*_intro(), sep(), ui.TextDisplay(f'## {icon} {name}\n{pages[page] or "No commands available."}')]
    if len(pages) > 1:
        children.extend([ui.TextDisplay(f'-# Page {page + 1}/{len(pages)}'),
                         ui.ActionRow(CategoryPageButton(ctx, name, page, -1, len(pages)),
                                      CategoryPageButton(ctx, name, page, 1, len(pages)))])
    children.extend([sep(), _links(), sep(), select_row(ctx, name)])
    view = ui.LayoutView(timeout=600)
    view.add_item(ui.Container(*children, accent_colour=HELP_ACCENT))
    return view


def main_panel(ctx):
    categories = command_categories(ctx.bot)
    count = sum(_count(entries) for entries in categories.values())
    details = (f'> -# Prefix · `{discord.utils.escape_markdown(_prefix(ctx))}`\n'
               f'> -# Commands · `{count:,}`\n> -# Modules · `{len(categories)}`\n'
               f'> -# Details · `{discord.utils.escape_markdown(_prefix(ctx))}help (command)`')
    view = ui.LayoutView(timeout=600)
    view.add_item(ui.Container(*_intro(), sep(), _section(details, ctx.bot), sep(), _links(), sep(),
                               select_row(ctx), accent_colour=HELP_ACCENT))
    return view


def _command_pages(command):
    root = _root(command)
    pages = [root]
    if isinstance(root, commands.Group):
        pages.extend(sorted((child for child in root.walk_commands() if _visible(child)),
                            key=lambda child: child.qualified_name.casefold()))
    if command not in pages:
        pages.append(command)
    return pages


def _category_for(bot, command):
    root = _root(command)
    return next((name for name, entries in command_categories(bot).items() if root in entries), 'Utility')


class CommandNavButton(ui.Button):
    def __init__(self, ctx, pages, page, step):
        super().__init__(emoji=E.UI_PREVIOUS if step < 0 else E.UI_NEXT, style=discord.ButtonStyle.secondary,
                         disabled=page + step < 0 or page + step >= len(pages))
        self.ctx, self.pages, self.page = ctx, pages, page + step

    async def callback(self, interaction):
        await interaction.response.edit_message(view=command_view(self.ctx, self.pages[self.page]))


class CommandCloseButton(ui.Button):
    def __init__(self):
        super().__init__(emoji=E.UI_CLOSE, style=discord.ButtonStyle.danger)

    async def callback(self, interaction):
        await interaction.response.defer()
        await interaction.message.delete()


class CommandSearch(ui.Modal, title='Search commands'):
    query = ui.TextInput(label='Command', placeholder='e.g. ban', max_length=100)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx

    async def on_submit(self, interaction):
        name = self.query.value.strip().lower()
        command = self.ctx.bot.get_command(name)
        if command is None:
            return await interaction.response.send_message('Command not found.', ephemeral=True)
        await interaction.response.send_message(view=command_view(self.ctx, command), ephemeral=True)


class SearchButton(ui.Button):
    def __init__(self, ctx):
        super().__init__(emoji='🔍', style=discord.ButtonStyle.secondary)
        self.ctx = ctx

    async def callback(self, interaction):
        await interaction.response.send_modal(CommandSearch(self.ctx))


class CommandJumpButton(ui.Button):
    def __init__(self, ctx, pages, page):
        super().__init__(emoji=E.UI_PAGE_JUMP, style=discord.ButtonStyle.secondary)
        self.ctx, self.pages, self.page = ctx, pages, page

    async def callback(self, interaction):
        async def allowed(submission):
            if submission.user.id != self.ctx.author.id:
                await submission.response.send_message("This menu isn't for you.", ephemeral=True)
                return False
            return True

        async def change_page(submission, target):
            await submission.response.edit_message(view=command_view(self.ctx, self.pages[target]))

        await interaction.response.send_modal(PageJump(page=self.page, pages=len(self.pages), allowed=allowed,
                                                       change_page=change_page,
                                                       search_items=[cmd.qualified_name for cmd in self.pages]))


class DetailToggle(ui.Button):
    def __init__(self, ctx, command, section, usage_open, flags_open):
        is_open = usage_open if section == 'usage' else flags_open
        super().__init__(emoji=E.UI_COLLAPSE if is_open else E.UI_EXPAND, style=discord.ButtonStyle.secondary)
        self.ctx, self.command, self.section = ctx, command, section
        self.usage_open, self.flags_open = usage_open, flags_open

    async def callback(self, interaction):
        usage_open = not self.usage_open if self.section == 'usage' else self.usage_open
        flags_open = not self.flags_open if self.section == 'flags' else self.flags_open
        await interaction.response.edit_message(view=command_view(self.ctx, self.command,
                                                                   usage_open=usage_open, flags_open=flags_open))


def command_view(ctx, command, *, usage_open=True, flags_open=False):
    pages = _command_pages(command)
    page = pages.index(command)
    aliases = ' '.join(f'`{alias}`' for alias in command.aliases) or '`n/a`'
    parameters = ' '.join(f'`{name}`' for name in command.clean_params) or '`n/a`'
    permissions = command.extras.get('perm')
    metadata = f'> {E.UI_ALIASES} Aliases · {aliases}\n> {E.UI_PARAMETERS} Parameters · {parameters}'
    if permissions and permissions != 'None':
        metadata += f'\n> {E.UI_PERMISSIONS} Permissions · `{permissions}`'
    description = (command.help or command.description or 'No description available.').split('\n')[0][:500]
    category = _category_for(ctx.bot, command)
    usage = _usage(ctx, command).replace('```', '')[:900]
    example = _example(ctx, command).replace('```', '')[:900]
    usage_text = '**Usage**\n-# Syntax and an example'
    if usage_open:
        usage_text += f'\n```\nSyntax: {usage}\nExample: {example}\n```'
    sections = [ui.Section(ui.TextDisplay(usage_text), accessory=DetailToggle(ctx, command, 'usage', usage_open, flags_open))]
    flags = command.extras.get('flags') or {}
    if flags:
        flag_text = f'**Flags**\n-# {len(flags)} flag{"s" if len(flags) != 1 else ""} you can add'
        if flags_open:
            flag_text += '\n' + '\n'.join(f'> `{name}` {description}' for name, description in flags.items())
        sections += [sep(), ui.Section(ui.TextDisplay(flag_text[:3500]),
                                       accessory=DetailToggle(ctx, command, 'flags', usage_open, flags_open))]
    view = OwnedHelpView(ctx)
    view.add_item(ui.Container(
        ui.TextDisplay(f'# {command.qualified_name}\n{description}\n-# {category}'),
        sep(), _section(metadata[:2000], ctx.bot), sep(), *sections,
        sep(), ui.TextDisplay(f'-# Page {page + 1}/{len(pages)}'),
        ui.ActionRow(CommandNavButton(ctx, pages, page, -1), CommandNavButton(ctx, pages, page, 1),
                     CommandJumpButton(ctx, pages, page), CommandCloseButton()), accent_colour=HELP_ACCENT,
    ))
    return view


class UsageHelpButton(ui.Button):
    def __init__(self, ctx):
        super().__init__(label='Help', emoji=E.UI_HELP, style=discord.ButtonStyle.secondary)
        self.ctx = ctx

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.edit_original_response(view=command_view(self.ctx, self.ctx.command))


def usage_view(ctx, *, missing=None, invalid=False):
    mention = getattr(getattr(ctx, 'author', None), 'mention', '')
    if missing:
        missing = ctx.command.extras.get('missing_names', {}).get(missing, missing)
        name = discord.utils.escape_markdown(str(missing))
        message = f'You need to provide `{name}`.'
    elif invalid:
        message = 'Please check the arguments you provided.'
    else:
        message = 'Please check the command usage.'
    lead = f'{mention} · ' if mention else ''
    usage = _brief_usage(ctx, ctx.command)
    example = _example(ctx, ctx.command).replace('`', '')[:1000]
    view = OwnedHelpView(ctx)
    if ctx.command.extras.get('capture_usage'):
        message = message.rstrip('.')
        view.add_item(ui.Container(ui.TextDisplay(f'{E.UI_WARNING} {lead}{message}'), sep(),
                                   ui.TextDisplay(f'> -# Usage · `{usage}`\n> -# Example · `{example}`'),
                                   accent_colour=HELP_ACCENT))
        return view
    view.add_item(ui.Container(ui.TextDisplay(f'{E.UI_WARNING} {lead}{message}\n**Usage** `{usage}`\n-# Example: `{example}`'),
                               sep(), ui.ActionRow(UsageHelpButton(ctx)), accent_colour=HELP_ACCENT))
    return view


async def show_usage(ctx, *, missing=None, invalid=False):
    author = getattr(ctx, 'author', None)
    mentions = discord.AllowedMentions(everyone=False, roles=False,
                                       users=[author] if author and getattr(author, 'id', None) else False,
                                       replied_user=False)
    return await ctx.send(view=usage_view(ctx, missing=missing, invalid=invalid), allowed_mentions=mentions)


class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name='help', description='Explore everything I can do')
    async def help(self, ctx: commands.Context, *, command: str | None = None):
        """Shows the help panel or details about a command."""
        if not command:
            return await ctx.send(view=main_panel(ctx))
        cmd = self.bot.get_command(command.lower())
        if cmd is None:
            safe_name = discord.utils.escape_mentions(discord.utils.escape_markdown(command[:100]))
            return await ctx.send(f'{E.CROSS} · No command named `{safe_name}` found.',
                                  allowed_mentions=discord.AllowedMentions.none())
        await ctx.send(view=command_view(ctx, cmd))


async def setup(bot):
    await bot.add_cog(Help(bot))
