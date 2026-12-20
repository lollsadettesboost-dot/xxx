"""Capture a Discord server in a portable, JSON-safe representation."""
import asyncio
import base64
import json

import aiohttp
import discord

from utils.public_fetch import fetch_public

ATTACHMENT_BUDGET = 15 * 1024 * 1024
ATTACHMENT_LIMIT = 5 * 1024 * 1024
MESSAGE_BUDGET = 32 * 1024 * 1024
CHANNEL_TYPES = {0, 2, 4, 5, 13, 15, 16}


def encoded(data):
    return base64.b64encode(data).decode('ascii') if data else None


def text_from_components(components):
    result = []
    def visit(item):
        kind = getattr(item, 'type', None)
        if getattr(kind, 'value', kind) == 10:
            content = getattr(item, 'content', None)
            if isinstance(content, str):
                result.append(content)
        for child in (getattr(item, 'children', None) or getattr(item, 'components', None) or []):
            visit(child)
    for item in components:
        visit(item)
    return '\n'.join(result)


def snapshot_overwrites(channel):
    result = []
    for target, overwrite in channel.overwrites.items():
        allow, deny = overwrite.pair()
        target_type = getattr(target, 'type', None)
        role = isinstance(target, discord.Role) or target_type is discord.Role
        result.append({'id': target.id, 'role': role, 'allow': allow.value, 'deny': deny.value})
    return result


async def has_threads(guild, channels):
    if await guild.active_threads():
        return True
    for channel in channels:
        if isinstance(channel, discord.TextChannel):
            async for _ in channel.archived_threads(limit=1):
                return True
            async for _ in channel.archived_threads(private=True, limit=1):
                return True
        elif isinstance(channel, discord.ForumChannel):
            async for _ in channel.archived_threads(limit=1):
                return True
    return False


async def asset_data(asset, warnings, label):
    if not asset:
        return None
    try:
        return encoded(await asset.read())
    except (discord.HTTPException, asyncio.TimeoutError, aiohttp.ClientError):
        warnings.append(f'Could not save {label}.')
        return None


async def snapshot_server(guild, per_channel=50):
    """Snapshot available server data and report omissions without hiding them."""
    if not 0 <= per_channel <= 200:
        raise ValueError('Choose 0–200 messages per channel.')
    if not guild.me:
        raise ValueError('The bot member is not available in this server.')
    warnings = []
    roles = await guild.fetch_roles()
    channels = await guild.fetch_channels()
    try:
        if await has_threads(guild, channels):
            warnings.append('Threads and forum posts are not included in the backup.')
    except (discord.HTTPException, asyncio.TimeoutError):
        warnings.append('Could not verify whether the server has threads or forum posts.')
    try:
        members = [member async for member in guild.fetch_members(limit=None)]
    except (discord.DiscordException, asyncio.TimeoutError):
        members = list(guild.members)
        warnings.append('Member list could not be fetched completely; cached members were used.')
    role_data = [{'id': r.id, 'name': r.name, 'colour': r.colour.value, 'hoist': r.hoist,
                  'mentionable': r.mentionable, 'permissions': r.permissions.value, 'position': r.position, 'managed': r.managed}
                 for r in roles if r.id != guild.id]
    channel_data = []
    for channel in channels:
        kind = channel.type.value
        if kind not in CHANNEL_TYPES:
            warnings.append(f'Unsupported channel type: {kind}.')
            continue
        channel_data.append({'id': channel.id, 'name': channel.name, 'type': kind, 'parent_id': channel.category_id,
                             'position': channel.position, 'topic': getattr(channel, 'topic', None),
                             'nsfw': bool(getattr(channel, 'nsfw', False)), 'slowmode': getattr(channel, 'slowmode_delay', 0),
                             'bitrate': getattr(channel, 'bitrate', None), 'user_limit': getattr(channel, 'user_limit', 0),
                             'rtc_region': str(channel.rtc_region) if getattr(channel, 'rtc_region', None) else None,
                             'overwrites': snapshot_overwrites(channel)})
    member_roles = {str(member.id): [role.id for role in member.roles if role.id != guild.id and not role.managed]
                    for member in members if not member.bot}
    member_roles = {uid: ids for uid, ids in member_roles.items() if ids}
    emojis = []
    try:
        fetched_emojis = await guild.fetch_emojis()
        for emoji in fetched_emojis[:100]:
            data = await asset_data(emoji, warnings, f'emoji {emoji.name}')
            if data:
                emojis.append({'name': emoji.name, 'data': data})
    except (discord.HTTPException, asyncio.TimeoutError):
        warnings.append('Could not fetch server emojis.')
    webhooks = []
    try:
        hooks = await guild.webhooks()
        for hook in hooks:
            if hook.type == discord.WebhookType.incoming and hook.channel_id:
                avatar = await asset_data(hook.avatar, warnings, f'webhook {hook.name} avatar')
                webhooks.append({'name': hook.name or 'Webhook', 'channel_id': hook.channel_id, 'avatar': avatar})
    except (discord.HTTPException, asyncio.TimeoutError):
        warnings.append('Could not fetch server webhooks.')
    messages = {}
    remaining = ATTACHMENT_BUDGET
    message_bytes = 0
    linked_attachments = False
    if per_channel:
        for channel in channels:
            if channel.type.value not in (0, 5):
                continue
            permissions = channel.permissions_for(guild.me)
            if not permissions.view_channel or not permissions.read_message_history:
                warnings.append(f'Could not read history in channel {channel.id}.')
                continue
            try:
                history = [item async for item in channel.history(limit=per_channel)]
            except (discord.HTTPException, asyncio.TimeoutError):
                warnings.append(f'Could not fetch history in channel {channel.id}.')
                continue
            saved = []
            for item in reversed(history):
                if item.is_system():
                    continue
                files, links = [], []
                for attachment in item.attachments:
                    if attachment.size <= ATTACHMENT_LIMIT and attachment.size <= remaining:
                        try:
                            data = await fetch_public(attachment.url, limit=min(ATTACHMENT_LIMIT, remaining))
                            remaining -= len(data)
                            files.append({'name': attachment.filename, 'data': encoded(data)})
                            continue
                        except (ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError):
                            pass
                    links.append(attachment.url)
                    linked_attachments = True
                embeds = [embed.to_dict() for embed in item.embeds if embed.type in (None, 'rich')][:10]
                content = item.content or text_from_components(item.components)
                if not content and not files and not links and not embeds:
                    continue
                entry = {'name': item.author.display_name[:80], 'avatar': str(item.author.display_avatar.url),
                         'content': content[:4000], 'embeds': embeds, 'files': files, 'links': links}
                message_bytes += len(json.dumps(entry, ensure_ascii=False).encode('utf-8'))
                if message_bytes > MESSAGE_BUDGET:
                    raise ValueError('Backup messages exceed the size limit; choose fewer messages per channel.')
                saved.append(entry)
            if saved:
                messages[str(channel.id)] = saved
    if linked_attachments:
        warnings.append('Some attachments were saved as links because of size limits or download errors.')
    images = {}
    for name in ('icon', 'banner', 'splash'):
        images[name] = await asset_data(getattr(guild, name, None), warnings, f'server {name}')
    everyone = next((role for role in roles if role.id == guild.id), None)
    if not everyone:
        raise ValueError('The @everyone role could not be found.')
    settings = {'verification': guild.verification_level.value, 'notifications': guild.default_notifications.value,
                'content_filter': guild.explicit_content_filter.value, 'afk_timeout': guild.afk_timeout,
                'afk_channel': guild.afk_channel.id if guild.afk_channel else None,
                'system_channel': guild.system_channel.id if guild.system_channel else None,
                'locale': guild.preferred_locale.value}
    return {'version': 1, 'source_id': guild.id, 'name': guild.name, 'roles': role_data, 'channels': channel_data,
            'everyone': everyone.permissions.value, 'member_roles': member_roles, 'emojis': emojis,
            'webhooks': webhooks, 'messages': messages, 'images': images, 'settings': settings, 'warnings': warnings}
