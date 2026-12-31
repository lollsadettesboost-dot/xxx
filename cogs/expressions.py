"""Manage server emojis and stickers without replacing existing assets."""
import asyncio
import io
import json
import re
import weakref

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils.components import Owned, panel, row
from utils.expression_media import MAX_INPUT, to_emoji, to_sticker
from utils.public_fetch import fetch_public
from utils.ui import box, error, success

CUSTOM_EMOJI = re.compile(r'<(a?):(\w+):(\d+)>')


class Expressions(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.rename_locks = weakref.WeakValueDictionary()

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

    @emoji.group(name='rename', invoke_without_command=True, case_insensitive=True,
                 extras={'perm': 'Manage Expressions', 'usage': 'emoji rename <emoji|name> <new name>'})
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def emoji_rename(self, ctx, target: str, name: str):
        """Rename one emoji or use emoji rename all to rename the server's emojis."""
        await Expressions.rename_emoji.callback(self, ctx, target, name)

    @emoji_rename.command(name='all', extras={'perm': 'Manage Expressions', 'usage': 'emoji rename all <base name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def emoji_rename_all(self, ctx, *, prefix: str):
        """Rename custom emojis in this server in place, using a numbered base name."""
        await self.bulk_rename(ctx, 'emoji', prefix)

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

    @commands.group(name='sticker', invoke_without_command=True, case_insensitive=True, extras={'usage': 'sticker <name>'})
    @commands.guild_only()
    async def sticker(self, ctx, *, name: str):
        """Send a server sticker by name or manage names with sticker rename."""
        await self.send_sticker(ctx, name)

    @sticker.command(name='send')
    async def sticker_send(self, ctx, *, name: str):
        """Send a sticker even if its name starts with a subcommand."""
        await self.send_sticker(ctx, name)

    @sticker.group(name='rename', invoke_without_command=True, case_insensitive=True,
                   extras={'perm': 'Manage Expressions', 'usage': 'sticker rename <name> <new name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def sticker_rename(self, ctx, target: str, *, new_name: str):
        """Rename one sticker or use sticker rename all to rename the server's stickers."""
        await Expressions.rename_sticker.callback(self, ctx, target, new_name=new_name)

    @sticker_rename.command(name='all', extras={'perm': 'Manage Expressions', 'usage': 'sticker rename all <base name>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_expressions=True)
    @commands.bot_has_guild_permissions(manage_expressions=True)
    async def sticker_rename_all(self, ctx, *, prefix: str):
        """Rename this server's stickers in place, using a numbered base name."""
        await self.bulk_rename(ctx, 'sticker', prefix)

    async def send_sticker(self, ctx, name):
        sticker = next((s for s in ctx.guild.stickers if s.name.casefold() == name.casefold()), None)
        if not sticker:
            return await ctx.send(view=error('Sticker not found.'))
        try:
            await ctx.send(stickers=[sticker], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await ctx.send(view=error('I could not send that sticker.'))

    async def bulk_rename(self, ctx, kind, prefix):
        prefix = prefix.strip()
        is_emoji = kind == 'emoji'
        plural = 'emojis' if is_emoji else 'stickers'
        valid = r'[a-zA-Z0-9_]+' if is_emoji else r'[a-zA-Z0-9_ -]+'
        if not re.fullmatch(valid, prefix):
            chars = 'letters, numbers and underscores' if is_emoji else 'letters, numbers, spaces, hyphens and underscores'
            return await ctx.send(view=error(f'Use only {chars} in the base name.'))

        fetch = ctx.guild.fetch_emojis if is_emoji else ctx.guild.fetch_stickers
        limit = 32 if is_emoji else 30
        try:
            assets = await fetch()
        except (discord.HTTPException, asyncio.TimeoutError):
            return await ctx.send(view=error(f'Could not list this server’s {plural}.'))
        editable = sorted((asset for asset in assets if not getattr(asset, 'managed', False)), key=lambda asset: asset.id)
        width = max(2, len(str(len(editable))))
        if len(prefix) + width > limit:
            return await ctx.send(view=error(f'Use a base name of at most {limit - width} characters for this batch.'))

        names = {}
        for asset in assets:
            names.setdefault(asset.name.casefold(), set()).add(asset.id)
        plan = []
        skipped = len(assets) - len(editable)
        for index, asset in enumerate(editable, 1):
            desired = f'{prefix}{index:0{width}d}'
            if asset.name == desired or names.get(desired.casefold(), set()) - {asset.id}:
                skipped += 1
            else:
                plan.append((asset.id, asset.name, desired))
        if not plan:
            return await ctx.send(view=error(f'No {plural} can be renamed with that base. Matching, managed or occupied names are skipped.'))

        owner = Owned(ctx)
        lock = self.rename_locks.setdefault(ctx.guild.id, asyncio.Lock())
        started = False
        confirm = ui.Button(label='Rename All', style=discord.ButtonStyle.danger)
        cancel = ui.Button(label='Cancel', style=discord.ButtonStyle.secondary)

        async def apply(i):
            nonlocal started
            if i.guild_id != ctx.guild.id or started or lock.locked():
                return await i.response.send_message('A rename is already running or this confirmation is unavailable.', ephemeral=True)
            if (not i.user.guild_permissions.manage_expressions or not i.guild.me or
                    not i.guild.me.guild_permissions.manage_expressions):
                return await i.response.send_message('You and I both need Manage Expressions.', ephemeral=True)
            started = True
            async with lock:
                await i.response.defer(ephemeral=True, thinking=True)
                try:
                    current = await fetch()
                except (discord.HTTPException, asyncio.TimeoutError):
                    started = False
                    return await i.followup.send(view=error(f'Could not refresh this server’s {plural}. Nothing was renamed.'), ephemeral=True)
                by_id = {asset.id: asset for asset in current}
                by_name = {}
                for asset in current:
                    by_name.setdefault(asset.name.casefold(), set()).add(asset.id)
                changed = failed = 0
                omitted = skipped
                for asset_id, previous, desired in plan:
                    asset = by_id.get(asset_id)
                    if (asset is None or asset.name != previous or getattr(asset, 'managed', False) or
                            by_name.get(desired.casefold(), set()) - {asset_id}):
                        omitted += 1
                        continue
                    try:
                        await asset.edit(name=desired, reason=f'Bulk {kind} rename requested by {i.user.id}')
                    except (discord.HTTPException, asyncio.TimeoutError):
                        failed += 1
                    else:
                        changed += 1
                        by_name[previous.casefold()].discard(asset_id)
                        by_name.setdefault(desired.casefold(), set()).add(asset_id)
                view.stop()
                result = success(f'Renamed **{changed}** {plural} · **{omitted}** skipped · **{failed}** failed.')
                try:
                    await i.followup.send(view=result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                except discord.NotFound:
                    if message:
                        await message.edit(view=result, allowed_mentions=discord.AllowedMentions.none())

        async def cancelled(i):
            nonlocal started
            if started:
                return await i.response.send_message('This rename has already started.', ephemeral=True)
            started = True
            view.stop()
            await i.response.edit_message(view=box(ui.TextDisplay('Rename cancelled.')))

        confirm.callback = owner.guard(apply)
        cancel.callback = owner.guard(cancelled)

        def display(name):
            return discord.utils.escape_markdown(discord.utils.escape_mentions(name)).replace('\n', ' ')[:80]

        examples = [f'{display(previous)} → {display(desired)}' for _, previous, desired in plan[:12]]
        summary = f'Rename **{len(plan)}** {plural} in place. **{skipped}** skipped.'
        if len(plan) > len(examples):
            examples.append(f'…and {len(plan) - len(examples)} more.')
        view = panel(ui.TextDisplay('### Rename All\n' + summary), ui.TextDisplay('\n'.join(examples)),
                     row(confirm, cancel), timeout=120)
        message = await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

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
