"""Optional source filters, coordinated with the existing automod listener."""
import asyncio
import datetime
import json
import re
import time
from collections import defaultdict, deque

import discord
from discord import ui
from discord.ext import commands
from cogs.automod import EMOJI_RE, NSFW_DOMAINS
from utils import db
from utils.ui import box, error, success

LINK = re.compile(r'https?://\S+', re.I)
INVITE = re.compile(r'(?:discord\.gg|discord(?:app)?\.com/invite)/[a-z0-9-]+', re.I)
RULES = ('words', 'links', 'invites', 'caps', 'spam', 'mentions', 'emojispam', 'nsfwlinks')


def default_config():
    return {'enabled': False, 'words': [], 'links': False, 'invites': False, 'caps': False, 'spam': False,
            'mentions': False, 'max_mentions': 5, 'emojispam': False, 'max_emojis': 7,
            'nsfwlinks': False, 'domains': list(NSFW_DOMAINS), 'punishments': {}, 'roles': [], 'channels': []}


class SourceFilter(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.configs = {}
        self.events = defaultdict(lambda: deque(maxlen=5))
        self.lock = asyncio.Lock()

    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS source_filters (guild_id INTEGER PRIMARY KEY, config TEXT NOT NULL)')
        await db.conn.commit()
        for guild_id, data in await db.fetchall('SELECT guild_id, config FROM source_filters'):
            self.configs[guild_id] = {**default_config(), **json.loads(data)}

    def config(self, guild_id):
        return self.configs.setdefault(guild_id, default_config())

    async def save(self, guild_id):
        await db.execute('INSERT OR REPLACE INTO source_filters VALUES (?, ?)', guild_id, json.dumps(self.config(guild_id)))

    async def scan(self, message):
        config = self.configs.get(message.guild.id)
        if not config or not config['enabled'] or message.author.guild_permissions.manage_messages:
            return
        if message.channel.id in config['channels'] or any(role.id in config['roles'] for role in message.author.roles):
            return
        text = message.content or ''
        rule = None
        if any(word in text.lower() for word in config['words']):
            rule = 'words'
        elif config['links'] and LINK.search(text):
            rule = 'links'
        elif config['invites'] and INVITE.search(text):
            rule = 'invites'
        elif config['caps'] and len(text) > 8:
            letters = [c for c in text if c.isascii() and c.isalpha()]
            if letters and sum(c.isupper() for c in letters) / len(letters) > .7:
                rule = 'caps'
        if not rule and config['spam']:
            events = self.events[message.guild.id, message.author.id]
            now = time.monotonic()
            events.append(now)
            if len(events) == 5 and now - events[0] <= 5:
                rule = 'spam'
        if not rule and config['mentions'] and len(message.mentions) >= config['max_mentions']:
            rule = 'mentions'
        if not rule and config['emojispam'] and len(EMOJI_RE.findall(text)) >= config['max_emojis']:
            rule = 'emojispam'
        if not rule and config['nsfwlinks'] and any(domain in url.lower() for url in LINK.findall(text) for domain in config['domains']):
            rule = 'nsfwlinks'
        if not rule:
            return
        try:
            await message.delete()
        except discord.HTTPException:
            return
        minutes = config['punishments'].get(rule)
        if minutes:
            try:
                await message.author.timeout(datetime.timedelta(minutes=minutes), reason=f'Automod filter: {rule}')
            except discord.HTTPException:
                pass
        try:
            await message.channel.send(view=box(ui.TextDisplay(f'{message.author.mention}, your message was removed: **{rule}**.')),
                                       delete_after=5, allowed_mentions=discord.AllowedMentions(users=[message.author], roles=False, everyone=False))
        except discord.HTTPException:
            pass
        return True

    async def exempt(self, ctx, action, target):
        match = re.fullmatch(r'<(?:@&|#)(\d+)>|\d+', target or '')
        ident = int(match.group(1) or match.group(0)) if match else 0
        kind = 'roles' if ctx.guild.get_role(ident) else 'channels' if ctx.guild.get_channel(ident) else None
        if action not in ('add', 'remove') or not kind:
            return await ctx.send(view=error('Use `filter exempt <add|remove> <role|channel>`.'))
        async with self.lock:
            entries = self.config(ctx.guild.id)[kind]
            if action == 'add' and ident not in entries:
                entries.append(ident)
            elif action == 'remove' and ident in entries:
                entries.remove(ident)
            await self.save(ctx.guild.id)
        await ctx.send(view=success('Source filter exemption updated; existing AutoMod settings are separate.'))

    @commands.command(name='filter', extras={'perm': 'Manage Server'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def filter(self, ctx, action: str = 'status', *, arguments: str = ''):
        """Configure optional word, link, spam and mention filters."""
        action = action.lower()
        args = arguments.strip().split()
        if action == 'exempt':
            return await self.exempt(ctx, args[0].lower() if args else '', args[1] if len(args) > 1 else '')
        async with self.lock:
            config = self.config(ctx.guild.id)
            if action in ('status', 'list'):
                if action == 'list':
                    text = ', '.join(config['words']) or 'None.'
                else:
                    text = '\n'.join(f'**{rule}**: {"on" if config[rule] else "off"}' for rule in ('enabled', 'links', 'invites', 'caps', 'spam', 'mentions', 'emojispam', 'nsfwlinks'))
                return await ctx.send(view=box(ui.TextDisplay('### Filter\n' + text[:3500])), allowed_mentions=discord.AllowedMentions.none())
            if action in ('on', 'off'):
                config['enabled'] = action == 'on'
            elif action in ('add', 'remove') and arguments.strip():
                word = arguments.strip().lower()[:200]
                if action == 'add' and word not in config['words']:
                    config['words'].append(word)
                elif action == 'remove' and word in config['words']:
                    config['words'].remove(word)
            elif action in ('links', 'invites', 'caps', 'spam', 'mentions', 'emojispam', 'nsfw'):
                key = 'nsfwlinks' if action == 'nsfw' else action
                if key in ('mentions', 'emojispam') and args:
                    if not args[0].isdigit() or not 1 <= int(args[0]) <= 100:
                        return await ctx.send(view=error('Choose a limit between 1 and 100.'))
                    config['max_mentions' if key == 'mentions' else 'max_emojis'] = int(args[0])
                    config[key] = True
                else:
                    config[key] = not config[key]
            elif action == 'nsfwdomain' and args:
                operation = args[0].lower()
                if operation == 'list':
                    return await ctx.send(view=box(ui.TextDisplay('### Blocked Domains\n' + ', '.join(config['domains'])[:3500])))
                if len(args) != 2 or operation not in ('add', 'remove'):
                    return await ctx.send(view=error('Use `filter nsfwdomain <add|remove|list> [domain]`.'))
                domain = args[1].lower()[:200]
                if operation == 'add' and domain not in config['domains']:
                    config['domains'].append(domain)
                elif operation == 'remove' and domain in config['domains']:
                    config['domains'].remove(domain)
            elif action == 'punishment' and args and args[0].lower() in RULES:
                rule = args[0].lower()
                mode = args[1].lower() if len(args) > 1 else 'delete'
                if mode == 'delete':
                    config['punishments'].pop(rule, None)
                elif mode == 'mute' and (len(args) < 3 or args[2].isdigit()) and 1 <= int(args[2] if len(args) > 2 else 5) <= 40320:
                    config['punishments'][rule] = int(args[2] if len(args) > 2 else 5)
                else:
                    return await ctx.send(view=error('Use `filter punishment <rule> <delete|mute> [minutes]`.'))
            else:
                return await ctx.send(view=error('Unknown filter action.'))
            await self.save(ctx.guild.id)
        await ctx.send(view=success('Filter configuration updated.'))

    async def toggle(self, ctx, key):
        async with self.lock:
            config = self.config(ctx.guild.id)
            config[key] = not config[key]
            config['enabled'] = True
            await self.save(ctx.guild.id)
            enabled = config[key]
        await ctx.send(view=success(f'{key.title()}: **{"on" if enabled else "off"}**.'))

    @commands.command(name='antilinks')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def antilinks(self, ctx):
        await self.toggle(ctx, 'links')

    @commands.command(name='antiinvites')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def antiinvites(self, ctx):
        await self.toggle(ctx, 'invites')

    @commands.command(name='antispam')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def antispam(self, ctx):
        await self.toggle(ctx, 'spam')

    @commands.command(name='anticaps')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def anticaps(self, ctx):
        await self.toggle(ctx, 'caps')

    @commands.command(name='filterexempt')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def filterexempt(self, ctx, action: str, target: str):
        await self.exempt(ctx, action.lower(), target)

    @commands.command(name='censor')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def censor(self, ctx, action: str, *, word: str = ''):
        if action.lower() == 'add' and word.strip():
            async with self.lock:
                config = self.config(ctx.guild.id)
                config['enabled'] = True
                await self.save(ctx.guild.id)
        await SourceFilter.filter.callback(self, ctx, action, arguments=word)


async def setup(bot):
    await bot.add_cog(SourceFilter(bot))
