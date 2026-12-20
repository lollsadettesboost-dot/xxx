"""Manage server emojis and stickers without replacing existing assets."""
import asyncio
import io
import json
import re

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils.expression_media import MAX_INPUT, to_emoji, to_sticker
from utils.public_fetch import fetch_public
from utils.ui import box, error, success

CUSTOM_EMOJI = re.compile(r'<(a?):(\w+):(\d+)>')


class Expressions(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def source_sticker(self, ctx):
        if ctx.message.stickers:
            return ctx.message.stickers[0]
        reference = ctx.message.reference
        if not reference:
            return None
        message = reference.resolved
        if not isinstance(message, discord.Message) and reference.message_id:
            try:
                message = await ctx.channel.fetch_message(reference.message_id)
            except discord.HTTPException:
                return None
        return message.stickers[0] if isinstance(message, discord.Message) and message.stickers else None

    async def upload_sticker(self, ctx, data, name):
        name = re.sub(r'[^a-zA-Z0-9_ -]', '', name or '').strip()[:30]
        if len(name) < 2:
            raise ValueError('Sticker names need at least two characters.')
        converted = await asyncio.to_thread(to_sticker, data)
        attachment = discord.File(io.BytesIO(converted), filename='sticker.png')
        try:
            return await ctx.guild.create_sticker(name=name, description='Added with the bot', emoji='⭐', file=attachment,
                                                  reason=f'Added by {ctx.author}')
        finally:
            attachment.close()

    @commands.group(name='emoji', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def emoji(self, ctx):
        """Manage this server's custom emojis."""
        await ctx.send(view=error('Use `emoji add`, `remove`, `rename` or `list`.'))

    @emoji.command(name='add')
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def emoji_add(self, ctx, name: str, url: str):
        if not re.fullmatch(r'[a-zA-Z0-9_]{2,32}', name):
            return await ctx.send(view=error('Emoji names need 2–32 letters, numbers or underscores.'))
        try:
            data = await fetch_public(url)
            created = await ctx.guild.create_custom_emoji(name=name, image=data, reason=f'Added by {ctx.author}')
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            return await ctx.send(view=error('I could not add that emoji.'))
        await ctx.send(view=success(f'Added {created}.'), allowed_mentions=discord.AllowedMentions.none())

    async def remove_emoji(self, ctx, target):
        match = CUSTOM_EMOJI.fullmatch(target)
        emoji = next((e for e in ctx.guild.emojis if (match and e.id == int(match.group(3))) or
                      (not match and (e.name == target or str(e.id) == target))), None)
        if not emoji:
            return await ctx.send(view=error('Emoji not found in this server.'))
        await emoji.delete(reason=f'Removed by {ctx.author}')
        await ctx.send(view=success('Emoji removed.'))

    @emoji.command(name='remove', aliases=['delete'])
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def emoji_remove(self, ctx, target: str):
        await self.remove_emoji(ctx, target)

    @emoji.command(name='rename')
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def emoji_rename(self, ctx, target: str, name: str):
        await Expressions.rename_emoji.callback(self, ctx, target, name)

    @emoji.command(name='list')
    @commands.guild_only()
    async def emoji_list(self, ctx):
        lines = [f'{emoji} `:{emoji.name}:`' for emoji in ctx.guild.emojis[:40]]
        await ctx.send(view=box(ui.TextDisplay('### Emojis\n' + (' '.join(lines) or 'None.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='deleteemoji')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def deleteemoji(self, ctx, target: str):
        await self.remove_emoji(ctx, target)

    @commands.command(name='steals')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    @commands.bot_has_permissions(read_message_history=True)
    async def steals(self, ctx):
        """Add unique stickers found in the last 100 channel messages."""
        stickers = {}
        async for message in ctx.channel.history(limit=100):
            for sticker in message.stickers:
                stickers.setdefault(sticker.id, sticker)
        if not stickers:
            return await ctx.send(view=error('No stickers found in the last 100 messages.'))
        added = failed = 0
        for sticker in stickers.values():
            try:
                data = await sticker.read()
                await self.upload_sticker(ctx, data, sticker.name)
                added += 1
            except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
                failed += 1
            await asyncio.sleep(.5)
        await ctx.send(view=success(f'Added **{added}** stickers; **{failed}** could not be added.'))

    @commands.command(name='raw')
    @commands.guild_only()
    async def raw(self, ctx):
        """Extract custom emoji tags from a replied-to message."""
        reference = ctx.message.reference
        if not reference or (reference.channel_id and reference.channel_id != ctx.channel.id):
            return await ctx.send(view=error('Reply to a message in this channel.'))
        message = reference.resolved
        if not isinstance(message, discord.Message) and reference.message_id:
            try:
                message = await ctx.channel.fetch_message(reference.message_id)
            except discord.HTTPException:
                message = None
        if not isinstance(message, discord.Message):
            return await ctx.send(view=error('The referenced message is unavailable.'))
        payload = {'content': message.content, 'components': [component.to_dict() for component in message.components],
                   'embeds': [embed.to_dict() for embed in message.embeds]}
        tags = list(dict.fromkeys(match.group(0) for match in CUSTOM_EMOJI.finditer(json.dumps(payload, ensure_ascii=False))))
        if not tags:
            return await ctx.send(view=error('No custom emojis found in that message.'))
        lines = []
        for tag in tags[:50]:
            line = f'`{tag}` {tag}'
            if sum(len(item) + 1 for item in lines) + len(line) > 3500:
                break
            lines.append(line)
        text = '\n'.join(lines)
        await ctx.send(view=box(ui.TextDisplay('### Custom Emojis\n' + text)), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='rename-emoji', aliases=['renameemoji'], extras={'perm': 'Manage Expressions', 'usage': 'rename-emoji <emoji|name> <new name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def rename_emoji(self, ctx, target: str, new_name: str):
        """Rename an existing server emoji in place."""
        match = CUSTOM_EMOJI.fullmatch(target)
        emoji = next((e for e in ctx.guild.emojis if (match and e.id == int(match.group(3))) or (not match and e.name == target)), None)
        name = re.sub(r'[^a-zA-Z0-9_]', '_', new_name)[:32]
        if not emoji:
            return await ctx.send(view=error('Emoji not found in this server.'))
        if len(name) < 2:
            return await ctx.send(view=error('The new name must contain at least two characters.'))
        try:
            await emoji.edit(name=name, reason=f'Renamed by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not rename that emoji.'))
        await ctx.send(view=success(f'Emoji renamed to **:{name}:**.'))

    @commands.command(name='rename-sticker', aliases=['renamesticker'], extras={'perm': 'Manage Expressions', 'usage': 'rename-sticker <name> <new name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def rename_sticker(self, ctx, target: str, *, new_name: str):
        """Rename an existing server sticker in place."""
        sticker = next((s for s in ctx.guild.stickers if s.name.casefold() == target.casefold()), None)
        name = re.sub(r'[^a-zA-Z0-9_ -]', '', new_name)[:30].strip()
        if not sticker:
            return await ctx.send(view=error('Sticker not found in this server.'))
        if len(name) < 2:
            return await ctx.send(view=error('The new name must contain at least two characters.'))
        try:
            await sticker.edit(name=name, reason=f'Renamed by {ctx.author}')
        except discord.HTTPException:
            return await ctx.send(view=error('I could not rename that sticker.'))
        await ctx.send(view=success(f'Sticker renamed to **{discord.utils.escape_markdown(name)}**.'))

    @commands.command(name='sticker', extras={'usage': 'sticker <name>'})
    @commands.guild_only()
    async def sticker(self, ctx, *, name: str):
        """Send a server sticker by name."""
        sticker = next((s for s in ctx.guild.stickers if s.name.casefold() == name.casefold()), None)
        if not sticker:
            return await ctx.send(view=error('Sticker not found.'))
        try:
            await ctx.send(stickers=[sticker], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await ctx.send(view=error('I could not send that sticker.'))

    @commands.command(name='findemoji', extras={'perm': 'Manage Expressions', 'usage': 'findemoji <emojis> or reply to a message'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def findemoji(self, ctx, *, text: str = ''):
        """Add up to ten custom emojis from a message to this server."""
        reference = ctx.message.reference
        if reference:
            message = reference.resolved
            if not isinstance(message, discord.Message) and reference.message_id:
                try:
                    message = await ctx.channel.fetch_message(reference.message_id)
                except discord.HTTPException:
                    message = None
            if isinstance(message, discord.Message):
                text += ' ' + message.content
        matches = CUSTOM_EMOJI.findall(text)[:10]
        if not matches:
            return await ctx.send(view=error('No custom emojis found.'))
        images = self.bot.get_cog('Image & Meme Tools')
        if not images:
            return await ctx.send(view=error('Image tools are unavailable.'))
        added, failed = [], []
        for animated, name, emoji_id in matches:
            url = f'https://cdn.discordapp.com/emojis/{emoji_id}.{"gif" if animated else "png"}?size=128'
            try:
                data = await images.fetch(url)
                emoji = await ctx.guild.create_custom_emoji(name=name, image=data, reason=f'Added by {ctx.author}')
            except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                failed.append(name)
            else:
                added.append(str(emoji))
        result = f'Added: {" ".join(added)}' if added else 'No emojis added.'
        if failed:
            result += '\nFailed: ' + ', '.join(f'`:{name}:`' for name in failed)
        await ctx.send(view=success(result), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='steal-sticker', aliases=['stealsticker'], extras={'perm': 'Manage Expressions', 'usage': 'steal-sticker [name|url] [name]'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def steal_sticker(self, ctx, arg: str = None, name: str = None):
        """Add a sticker from a message, image attachment or URL."""
        sticker = await self.source_sticker(ctx)
        try:
            if sticker:
                data, chosen = await sticker.read(), arg or sticker.name
            elif ctx.message.attachments:
                attachment = ctx.message.attachments[0]
                if attachment.size > MAX_INPUT:
                    raise ValueError('The image is too large.')
                data, chosen = await attachment.read(), arg or 'stolen_sticker'
            elif arg and arg.startswith(('https://', 'http://')):
                data, chosen = await fetch_public(arg), name or 'stolen_sticker'
            else:
                raise ValueError('Reply to a sticker, attach an image or provide a URL.')
            created = await self.upload_sticker(ctx, data, chosen)
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return await ctx.send(view=error(str(exc) if isinstance(exc, ValueError) else 'I could not add that sticker.'))
        await ctx.send(view=success(f'Sticker **{discord.utils.escape_markdown(created.name)}** added.'))

    @commands.command(name='find-sticker', aliases=['findsticker'], extras={'perm': 'Manage Expressions'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def find_sticker(self, ctx):
        """Copy a sticker from a message to this server."""
        sticker = await self.source_sticker(ctx)
        if not sticker:
            return await ctx.send(view=error('Reply to a message containing a sticker.'))
        try:
            created = await self.upload_sticker(ctx, await sticker.read(), sticker.name)
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return await ctx.send(view=error(str(exc) if isinstance(exc, ValueError) else 'I could not add that sticker.'))
        await ctx.send(view=success(f'Sticker **{discord.utils.escape_markdown(created.name)}** added.'))

    @commands.command(name='emoji2sticker', extras={'perm': 'Manage Expressions', 'usage': 'emoji2sticker <emoji> [name]'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def emoji2sticker(self, ctx, emoji: str = None, *, name: str = None):
        """Convert a custom emoji or attachment into a sticker."""
        match = CUSTOM_EMOJI.fullmatch(emoji or '')
        images = self.bot.get_cog('Image & Meme Tools')
        try:
            if match and images:
                animated, original_name, emoji_id = match.groups()
                data = await images.fetch(f'https://cdn.discordapp.com/emojis/{emoji_id}.{"gif" if animated else "png"}?size=512')
                chosen = name or original_name
            elif ctx.message.attachments:
                attachment = ctx.message.attachments[0]
                if attachment.size > MAX_INPUT:
                    raise ValueError('The image is too large.')
                data, chosen = await attachment.read(), name or emoji or 'emoji_sticker'
            else:
                raise ValueError('Provide a custom emoji or an attachment.')
            created = await self.upload_sticker(ctx, data, chosen)
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return await ctx.send(view=error(str(exc) if isinstance(exc, ValueError) else 'I could not create that sticker.'))
        await ctx.send(view=success(f'Sticker **{discord.utils.escape_markdown(created.name)}** created.'))

    @commands.command(name='sticker2emoji', extras={'perm': 'Manage Expressions', 'usage': 'sticker2emoji [name]'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def sticker2emoji(self, ctx, *, name: str = None):
        """Convert a sticker in a message into a server emoji."""
        sticker = await self.source_sticker(ctx)
        if not sticker:
            return await ctx.send(view=error('Reply to a message containing a sticker.'))
        chosen = re.sub(r'[^a-zA-Z0-9_]', '_', name or sticker.name)[:32]
        if len(chosen) < 2:
            chosen = ('s_' + chosen)[:32]
        try:
            data = await asyncio.to_thread(to_emoji, await sticker.read())
            created = await ctx.guild.create_custom_emoji(name=chosen, image=data, reason=f'Added by {ctx.author}')
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return await ctx.send(view=error(str(exc) if isinstance(exc, ValueError) else 'I could not create that emoji.'))
        await ctx.send(view=success(f'{created} **:{chosen}:** created.'), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Expressions(bot))
