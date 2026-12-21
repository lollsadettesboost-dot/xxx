"""Additional roleplay actions from the source bot."""
import aiohttp
import discord
import random
from discord import ui
from discord.ext import commands

from utils.ui import box, neutral_box

from utils.roleplay_actions import GIF_ACTIONS, TEXT_ACTIONS
from utils.roleplay_response import prepare_counts, response_view


class SourceRoleplay(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.session = None
        self.registered = []
        for name in (*GIF_ACTIONS, *TEXT_ACTIONS, 'sex', 'fuck'):
            if not bot.get_command(name):
                self.register(name)

    async def cog_load(self):
        await prepare_counts()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5))

    async def cog_unload(self):
        for name in self.registered:
            self.bot.remove_command(name)
        if self.session:
            await self.session.close()

    def register(self, name):
        async def run(ctx, target: discord.Member = None):
            await self.action(ctx, name, target)
        self.bot.add_command(commands.Command(run, name=name, help=f'{name.title()} roleplay action.',
                                              extras={'perm': 'None', 'usage': f'{name} [@user]'}))
        self.registered.append(name)

    async def action(self, ctx, name, target):
        author = discord.utils.escape_markdown(ctx.author.display_name)
        other = discord.utils.escape_markdown(target.display_name) if target else None
        if name in ('sex', 'fuck'):
            is_nsfw = bool(ctx.guild and getattr(ctx.channel, 'is_nsfw', lambda: False)())
            if not is_nsfw:
                if name == 'fuck':
                    return await ctx.send(view=box(ui.TextDisplay(random.choice(("Yeah, that's frustrating.", 'Ugh, mood.', 'Big same energy.')))))
                return await ctx.send(view=box(ui.TextDisplay('This command is available in age-restricted channels.')))
            verb = 'fucks' if name == 'fuck' else 'sexes'
            text = f'**{author}** {verb}' + (f' **{other}**' if other else '')
            return await self.send_gif(ctx, text, 'fuck', name, target)
        if name in TEXT_ACTIONS:
            verb, emoji = TEXT_ACTIONS[name]
            if name in ('nutkick', 'spank'):
                text = f'**{author}** {verb} **{other}** {emoji}' if other else f'**{author}** {verb} the air {emoji}'
            else:
                text = f'**{author}** {verb} {emoji}'
            card_target = target if name in ('nutkick', 'spank') else None
            return await ctx.send(view=await response_view(ctx, name, card_target, text), allowed_mentions=discord.AllowedMentions.none())
        verb = GIF_ACTIONS[name]
        text = f'**{author}** {verb}' + (f' **{other}**' if other else '')
        await self.send_gif(ctx, text, name, name, target)

    async def send_gif(self, ctx, text, endpoint, name, target):
        url = None
        try:
            async with self.session.get(f'https://nekos.best/api/v2/{endpoint}') as response:
                if response.status == 200:
                    body = await response.json(content_type=None)
                    if isinstance(body, dict):
                        entries = body.get('results') or []
                        url = entries[0].get('url') if isinstance(entries, list) and entries and isinstance(entries[0], dict) else body.get('url')
        except (aiohttp.ClientError, TimeoutError, ValueError):
            pass
        if not isinstance(url, str) or not url.startswith('https://'):
            url = None
        view = await response_view(ctx, name, target, text, url)
        await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='roleplay', aliases=['rp'], extras={'usage': 'roleplay <action>'})
    async def roleplay(self, ctx, *, action: str):
        """Post a roleplay action."""
        author = discord.utils.escape_markdown(ctx.author.display_name)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'*{author} {action[:3300]}*')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='interact')
    async def interact(self, ctx):
        """List roleplay actions."""
        from cogs.roleplay import ACTIONS
        names = sorted(set(ACTIONS) | set(GIF_ACTIONS) | set(TEXT_ACTIONS))
        await ctx.send(view=box(ui.TextDisplay('### Interaction Commands\n' + ', '.join(f'`{name}`' for name in names))))

    @commands.command(name='spark')
    async def spark(self, ctx):
        """Spark up a conversation."""
        name = discord.utils.escape_markdown(ctx.author.display_name)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'✨ **{name}** sparks up the conversation!')),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SourceRoleplay(bot))
