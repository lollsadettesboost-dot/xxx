"""Offline server restore; refuses persisted bot references to replaced IDs."""
import asyncio
import base64
import io
import json
import os
import re
import time
from pathlib import Path

import discord

from utils.restoreguard import referenced_files, referenced_tables
from utils.serverbackup import has_threads, snapshot_server


class RestoreBlocked(Exception):
    pass


def unpack(value):
    return base64.b64decode(value, validate=True) if value else None


def validate_snapshot(data):
    if not isinstance(data, dict) or data.get('version') != 1:
        raise RestoreBlocked('Unsupported backup format.')
    if data.get('warnings'):
        raise RestoreBlocked('This backup has omissions; create a complete backup before restoring.')
    if not all(isinstance(data.get(key), kind) for key, kind in (
        ('source_id', int), ('roles', list), ('channels', list), ('messages', dict), ('member_roles', dict),
        ('emojis', list), ('webhooks', list), ('images', dict), ('settings', dict))):
        raise RestoreBlocked('Backup structure is incomplete.')
    try:
        roles = {int(role['id']) for role in data['roles']}
        channels = {int(channel['id']): channel for channel in data['channels']}
        if (len(roles) != len(data['roles']) or len(channels) != len(data['channels']) or
                roles & set(channels) or data['source_id'] in roles | set(channels)):
            raise ValueError('Duplicate IDs')
        for role in data['roles']:
            if any(type(role[key]) is not int for key in ('id', 'permissions', 'position', 'colour')):
                raise ValueError('Invalid role values')
            if not 0 <= role['colour'] <= 0xFFFFFF or role['permissions'] < 0:
                raise ValueError('Invalid role permissions or colour')
            if not isinstance(role['name'], str) or not 1 <= len(role['name']) <= 100 or type(role['managed']) is not bool:
                raise ValueError('Invalid role')
        valid_roles = roles | {data['source_id']}
        for channel in data['channels']:
            if (type(channel['id']) is not int or channel['type'] not in (0, 2, 4, 5, 13, 15, 16) or
                    not isinstance(channel['name'], str) or not 1 <= len(channel['name']) <= 100):
                raise ValueError('Unsupported channel')
            parent = channel['parent_id']
            if parent is not None and (parent not in channels or channels[parent]['type'] != 4):
                raise ValueError('Missing parent category')
            if channel['type'] == 4 and parent is not None:
                raise ValueError('Nested categories are not supported')
            if any(type(channel[key]) is not int for key in ('position', 'slowmode', 'user_limit')):
                raise ValueError('Invalid channel values')
            if channel['bitrate'] is not None and type(channel['bitrate']) is not int:
                raise ValueError('Invalid channel bitrate')
            for overwrite in channel['overwrites']:
                if any(type(overwrite[key]) is not int for key in ('allow', 'deny', 'id')) or type(overwrite['role']) is not bool:
                    raise ValueError('Invalid overwrite')
                if overwrite['role'] and overwrite['id'] not in valid_roles:
                    raise ValueError('Missing role overwrite')
        for uid, values in data['member_roles'].items():
            int(uid)
            if not set(values) <= roles:
                raise ValueError('Missing member role')
        for channel_id, messages in data['messages'].items():
            channel = channels[int(channel_id)]
            if channel['type'] not in (0, 5) or not isinstance(messages, list):
                raise ValueError('Invalid message channel')
            for message in messages:
                content = message.get('content', '')
                links = message.get('links', [])
                if not isinstance(content, str) or not isinstance(links, list) or not all(isinstance(link, str) for link in links):
                    raise ValueError('Invalid message content')
                if len((content + '\n' + '\n'.join(links)).strip()) > 2000 or len(message.get('embeds', [])) > 10 or len(message.get('files', [])) > 10:
                    raise ValueError('Message exceeds Discord limits')
                for embed in message.get('embeds', []):
                    discord.Embed.from_dict(embed)
                for file in message.get('files', []):
                    unpack(file['data'])
        for emoji in data['emojis']:
            unpack(emoji['data'])
        for hook in data['webhooks']:
            if int(hook['channel_id']) not in channels:
                raise ValueError('Missing webhook channel')
            unpack(hook.get('avatar'))
        for value in data['images'].values():
            unpack(value)
        if type(data['everyone']) is not int or data['everyone'] < 0:
            raise ValueError('Invalid everyone permissions')
        settings = data['settings']
        discord.VerificationLevel(settings['verification'])
        discord.NotificationLevel(settings['notifications'])
        discord.ContentFilter(settings['content_filter'])
        discord.Locale(settings['locale'])
        int(settings['afk_timeout'])
        for key in ('afk_channel', 'system_channel'):
            if settings[key] is not None and settings[key] not in channels:
                raise ValueError('Missing server settings channel')
        if settings['afk_channel'] is not None and channels[settings['afk_channel']]['type'] != 2:
            raise ValueError('Invalid AFK channel')
        if settings['system_channel'] is not None and channels[settings['system_channel']]['type'] not in (0, 5):
            raise ValueError('Invalid system channel')
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise RestoreBlocked(f'The backup cannot be restored safely: {exc}.') from exc


def write_safety_backup(data):
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(payload) > 64 * 1024 * 1024:
        raise RestoreBlocked('The safety snapshot exceeds the supported size limit.')
    directory = Path('data/restore-safety')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f'server-{data["source_id"]}-{time.time_ns()}.json'
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


async def prepare_restore(guild, database, data):
    """Check all known references and take a safety snapshot before any deletion."""
    validate_snapshot(data)
    if not guild.me or not guild.me.guild_permissions.administrator:
        raise RestoreBlocked('The bot requires Administrator in the target server.')
    features = set(guild.features)
    if any(channel['type'] in (5, 13, 15, 16) for channel in data['channels']) and 'COMMUNITY' not in features:
        raise RestoreBlocked('The target server does not support the backed-up community channel types.')
    for image, feature in (('banner', 'BANNER'), ('splash', 'INVITE_SPLASH')):
        if data['images'].get(image) and feature not in features:
            raise RestoreBlocked(f'The target server does not support the backed-up {image}.')
    roles, channels, emojis, hooks = await asyncio.gather(guild.fetch_roles(), guild.fetch_channels(),
                                                           guild.fetch_emojis(), guild.webhooks())
    try:
        if await has_threads(guild, channels):
            raise RestoreBlocked('The server contains threads that this backup format cannot restore.')
    except (discord.HTTPException, asyncio.TimeoutError) as exc:
        raise RestoreBlocked('Could not verify whether the server has threads or forum posts.') from exc
    for role in roles:
        if role.id != guild.id and not role.managed and not role.is_assignable():
            raise RestoreBlocked('The bot cannot delete at least one existing role because of role hierarchy.')
    ids = {item.id for item in (*roles, *channels, *emojis, *hooks)}
    references = await referenced_tables(database, guild.id, ids)
    try:
        references |= referenced_files('data', guild.id, ids)
    except (OSError, UnicodeError, ValueError) as exc:
        raise RestoreBlocked('Could not inspect all saved bot configuration files.') from exc
    if references:
        raise RestoreBlocked('Existing bot settings reference resources that would be replaced: ' + ', '.join(sorted(references)) + '.')
    managed = {}
    for item in data['roles']:
        if item['managed']:
            matches = [role for role in roles if role.managed and role.name == item['name']]
            if len(matches) != 1:
                raise RestoreBlocked('A managed role in the backup cannot be mapped uniquely.')
            managed[item['id']] = matches[0]
    members = {}
    member_ids = {int(uid) for uid in data['member_roles']}
    member_ids.update(overwrite['id'] for channel in data['channels'] for overwrite in channel['overwrites'] if not overwrite['role'])
    required = {overwrite['id'] for channel in data['channels'] for overwrite in channel['overwrites'] if not overwrite['role']}
    for uid in member_ids:
        try:
            members[uid] = await guild.fetch_member(uid)
        except discord.NotFound:
            if uid in required:
                raise RestoreBlocked('A member used in a channel overwrite is absent from the target server.')
        except (discord.HTTPException, asyncio.TimeoutError) as exc:
            raise RestoreBlocked('Could not verify members needed for the restore.') from exc
    for uid, ids in data['member_roles'].items():
        member = members.get(int(uid))
        if ids and member and (member.id == guild.owner_id or member.top_role >= guild.me.top_role):
            raise RestoreBlocked('The bot cannot restore roles for at least one member because of role hierarchy.')
    for messages in data['messages'].values():
        for message in messages:
            if any(len(unpack(file['data'])) > guild.filesize_limit for file in message.get('files', [])):
                raise RestoreBlocked('A saved attachment exceeds the target server upload limit.')
    safety = await snapshot_server(guild, 200)
    if safety['warnings']:
        raise RestoreBlocked('A complete safety backup could not be captured: ' + '; '.join(safety['warnings'][:3]))
    safety_path = write_safety_backup(safety)
    return roles, channels, emojis, managed, members, safety_path


async def restore(guild, database, data):
    """Rebuild a server. On any API failure, stop and preserve the safety backup."""
    roles, channels, emojis, managed, members, safety_path = await prepare_restore(guild, database, data)
    print(f'Safety snapshot: {safety_path}', flush=True)
    reason = 'Offline server backup restore'
    role_map = {data['source_id']: guild.default_role}
    role_map.update(managed)
    channel_map = {}
    try:
        for channel in channels:
            await channel.delete(reason=reason)
        for role in roles:
            if role.id != guild.id and not role.managed:
                await role.delete(reason=reason)
        for emoji in emojis:
            await emoji.delete(reason=reason)
        for item in sorted((r for r in data['roles'] if not r['managed']), key=lambda r: r['position']):
            role_map[item['id']] = await guild.create_role(name=item['name'], permissions=discord.Permissions(item['permissions']),
                colour=discord.Colour(item['colour']), hoist=item['hoist'], mentionable=item['mentionable'], reason=reason)
        await guild.default_role.edit(permissions=discord.Permissions(data['everyone']), reason=reason)

        def overwrites(item):
            result = {}
            for entry in item['overwrites']:
                subject = role_map[entry['id']] if entry['role'] else members[entry['id']]
                result[subject] = discord.PermissionOverwrite.from_pair(discord.Permissions(entry['allow']), discord.Permissions(entry['deny']))
            return result

        categories = sorted((c for c in data['channels'] if c['type'] == 4), key=lambda c: c['position'])
        for item in categories:
            channel_map[item['id']] = await guild.create_category(item['name'], overwrites=overwrites(item), position=item['position'], reason=reason)
        for item in sorted((c for c in data['channels'] if c['type'] != 4), key=lambda c: c['position']):
            common = {'category': channel_map.get(item['parent_id']), 'position': item['position'], 'overwrites': overwrites(item), 'reason': reason}
            if item['type'] in (0, 5):
                channel = await guild.create_text_channel(item['name'], topic=item['topic'], nsfw=item['nsfw'],
                    slowmode_delay=item['slowmode'], news=item['type'] == 5, **common)
            elif item['type'] in (2, 13):
                create = guild.create_stage_channel if item['type'] == 13 else guild.create_voice_channel
                channel = await create(item['name'], bitrate=min(item['bitrate'] or 64000, guild.bitrate_limit),
                    user_limit=item['user_limit'], rtc_region=item['rtc_region'], nsfw=item['nsfw'], **common)
            else:
                channel = await guild.create_forum(item['name'], topic=item['topic'], nsfw=item['nsfw'],
                    slowmode_delay=item['slowmode'], media=item['type'] == 16, **common)
            channel_map[item['id']] = channel
        s, images = data['settings'], data['images']
        image_options = {name: unpack(images[name]) for name in ('icon', 'banner', 'splash') if images.get(name)}
        await guild.edit(name=data['name'], verification_level=discord.VerificationLevel(s['verification']),
            default_notifications=discord.NotificationLevel(s['notifications']), explicit_content_filter=discord.ContentFilter(s['content_filter']),
            afk_timeout=s['afk_timeout'], afk_channel=channel_map.get(s['afk_channel']), system_channel=channel_map.get(s['system_channel']),
            preferred_locale=discord.Locale(s['locale']), reason=reason, **image_options)
        for item in data['emojis']:
            await guild.create_custom_emoji(name=item['name'], image=unpack(item['data']), reason=reason)
        for item in data['webhooks']:
            await channel_map[item['channel_id']].create_webhook(name=item['name'], avatar=unpack(item.get('avatar')), reason=reason)
        for uid, ids in data['member_roles'].items():
            member = members.get(int(uid))
            if member and ids:
                await member.add_roles(*(role_map[role_id] for role_id in ids), reason=reason)
        for old_id, messages in data['messages'].items():
            hook = await channel_map[int(old_id)].create_webhook(name='Server restore', reason=reason)
            try:
                for message in messages:
                    content = message.get('content', '')
                    links = message.get('links', [])
                    if links:
                        content = (content + '\n' + '\n'.join(links)).strip()
                    if len(content) > 2000:
                        raise RestoreBlocked('Restored message and links exceed Discord limits.')
                    files = [discord.File(io.BytesIO(unpack(file['data'])), filename=file['name']) for file in message.get('files', [])]
                    embeds = [discord.Embed.from_dict(item) for item in message.get('embeds', [])]
                    username = re.sub('discord', 'd1scord', str(message.get('name') or 'Unknown'), flags=re.I)
                    username = re.sub('clyde', 'cl1de', username, flags=re.I)[:80]
                    await hook.send(content=content or None, username=username, avatar_url=message.get('avatar') or None,
                                    files=files, embeds=embeds, allowed_mentions=discord.AllowedMentions.none(), wait=True)
            finally:
                await hook.delete(reason=reason)
    except Exception as exc:
        raise RestoreBlocked(f'Restore stopped after a Discord error. The server may be partial; retry with safety snapshot {safety_path}.') from exc
    return safety_path
