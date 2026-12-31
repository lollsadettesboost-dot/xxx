"""Copy Discord guild expressions and record the new identities for message replay."""

import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field

import aiohttp
import discord

from utils import db
from utils.public_fetch import fetch_public

EMOJI_MAP_SCHEMA = '''
CREATE TABLE IF NOT EXISTS clone_emoji_map (
    source_guild INTEGER NOT NULL, target_guild INTEGER NOT NULL, source_emoji INTEGER NOT NULL,
    target_emoji INTEGER,
    PRIMARY KEY (source_guild, target_guild, source_emoji)
);
'''

DEFAULT_EMOJI_BASE = 'liability'
MAX_EMOJI_BYTES = 256 * 1024


def emoji_base(value):
    if not re.fullmatch(r'[A-Za-z0-9_]{1,28}', value):
        raise ValueError('Use 1–28 letters, numbers, or underscores for the emoji base name.')
    return value


@dataclass
class EmojiCopy:
    created: int = 0
    reused: int = 0
    skipped: int = 0
    failed: int = 0
    mapping: dict = field(default_factory=dict)
    destination_ids: set[int] | None = None
    reasons: Counter = field(default_factory=Counter)

    def note(self, field, reason):
        setattr(self, field, getattr(self, field) + 1)
        self.reasons[reason] += 1

    def summary(self):
        lines = [f'**{self.created}** copied · **{self.reused}** reused · '
                 f'**{self.skipped}** skipped · **{self.failed}** failed.']
        lines.extend(f'• {reason}: {count}' for reason, count in self.reasons.items())
        return '\n'.join(lines)


async def emoji_access(source, target, user_id):
    if source is None or target is None or source.id == target.id:
        return False
    try:
        for guild in (source, target):
            actor = await guild.fetch_member(user_id)
            if not guild.me or not all(member.guild_permissions.manage_expressions for member in (actor, guild.me)):
                return False
    except (discord.HTTPException, asyncio.TimeoutError):
        return False
    return True


async def stored_emoji_map(source, target):
    if source is None or target is None or source.id == target.id:
        return {}
    records = await db.fetchall(
        'SELECT source_emoji,target_emoji FROM clone_emoji_map WHERE source_guild=? AND target_guild=? '
        'AND target_emoji IS NOT NULL', source.id, target.id)
    if not records:
        return {}
    try:
        available = await target.fetch_emojis()
    except (discord.HTTPException, asyncio.TimeoutError):
        available = target.emojis
    current = {emoji.id: emoji for emoji in available}
    return {source_id: current[target_id] for source_id, target_id in records if target_id in current}


def restriction_ids(emoji):
    # Emoji.roles filters out any role absent from the guild cache. Retain the
    # complete IDs from the API so a cache miss cannot make a copy unrestricted.
    raw = getattr(emoji, '_roles', None)
    return tuple(raw) if raw is not None else tuple(role.id for role in emoji.roles)


async def map_roles(source, target, required):
    if not required:
        return {}
    try:
        source_roles, target_roles = await asyncio.gather(source.fetch_roles(), target.fetch_roles())
    except (discord.HTTPException, asyncio.TimeoutError):
        return {}
    result = {}
    for role in source_roles:
        if role.id not in required:
            continue
        candidates = [other for other in target_roles if not role.managed and not other.managed and
                      other.id != target.id and other.name == role.name and other.permissions == role.permissions]
        if len(candidates) == 1:
            result[role.id] = candidates[0]
    return result


async def copy_emojis(source, target, base, user_id, stop, *, timeout):
    base = emoji_base(base)
    result = EmojiCopy()
    if stop.is_set():
        return result
    if not await emoji_access(source, target, user_id):
        result.note('failed', 'Manage Expressions is required in both servers')
        return result
    try:
        originals, target_emojis = await asyncio.gather(source.fetch_emojis(), target.fetch_emojis())
    except (discord.HTTPException, asyncio.TimeoutError):
        result.note('failed', 'Discord could not list the source or destination emojis')
        return result

    existing = {emoji.id: emoji for emoji in target_emojis}
    result.destination_ids = set(existing)
    taken = {emoji.name.casefold() for emoji in target_emojis}
    occupied = Counter(emoji.animated for emoji in target_emojis if not emoji.managed)
    required = {role for emoji in originals if not emoji.managed for role in restriction_ids(emoji)}
    roles = await map_roles(source, target, required)
    number = 1
    for original in sorted(originals, key=lambda emoji: emoji.id):
        if stop.is_set():
            break
        if original.managed:
            result.note('skipped', 'Managed emoji')
            continue
        args = source.id, target.id, original.id
        previous = await db.fetchone(
            'SELECT target_emoji FROM clone_emoji_map WHERE source_guild=? AND target_guild=? AND source_emoji=?', *args)
        if previous is not None:
            if previous[0] in existing:
                result.mapping[original.id] = existing[previous[0]]
                result.reused += 1
                continue
            if previous[0] is None:
                result.note('failed', 'Earlier creation unconfirmed; inspect destination')
                continue
        needed = restriction_ids(original)
        if any(role not in roles for role in needed):
            result.note('skipped', 'Could not safely match all emoji role restrictions')
            continue
        if occupied[original.animated] >= target.emoji_limit:
            result.note('skipped', 'No animated slots available' if original.animated else 'No static slots available')
            continue
        while f'{base}{number:02}'.casefold() in taken:
            number += 1
        name = f'{base}{number:02}'
        if len(name) > 32:
            result.note('skipped', 'No free numbered name within Discord’s name limit')
            continue
        ext = 'gif' if original.animated else 'png'
        try:
            # discord.py's Emoji.url can return animated WebP; the create API
            # accepts GIF, so request the Discord CDN's GIF format explicitly.
            asset = await fetch_public(f'https://cdn.discordapp.com/emojis/{original.id}.{ext}',
                                       limit=MAX_EMOJI_BYTES, timeout_seconds=timeout)
            signature = (b'GIF87a', b'GIF89a') if original.animated else (b'\x89PNG\r\n\x1a\n',)
            if not asset.startswith(signature):
                raise ValueError('Unexpected emoji image format.')
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            result.note('failed', 'Could not download the original emoji image')
            continue
        if stop.is_set():
            break
        if not await emoji_access(source, target, user_id):
            result.note('failed', 'Expression permissions changed; stopped copying emojis')
            break
        if stop.is_set():
            break
        async with db.transaction() as conn:
            if previous is not None:
                await conn.execute('DELETE FROM clone_emoji_map WHERE source_guild=? AND target_guild=? '
                                   'AND source_emoji=? AND target_emoji=?', (*args, previous[0]))
            async with conn.execute(
                'INSERT OR IGNORE INTO clone_emoji_map (source_guild,target_guild,source_emoji) VALUES (?,?,?)',
                args,
            ) as cursor:
                if cursor.rowcount != 1:
                    result.note('skipped', 'Another clone is handling this emoji')
                    continue
        try:
            copied = await target.create_custom_emoji(name=name, image=asset, roles=[roles[role] for role in needed],
                                                      reason=f'Server emoji clone requested by {user_id}')
        except (discord.HTTPException, asyncio.TimeoutError, OSError, ValueError) as exc:
            status = getattr(exc, 'status', 0)
            if isinstance(exc, ValueError) or 400 <= status < 500:
                await db.execute('DELETE FROM clone_emoji_map WHERE source_guild=? AND target_guild=? '
                                 'AND source_emoji=? AND target_emoji IS NULL', *args)
            result.note('failed', 'Discord refused or could not confirm emoji creation')
            continue
        await db.execute('UPDATE clone_emoji_map SET target_emoji=? WHERE source_guild=? AND target_guild=? AND source_emoji=?',
                         copied.id, *args)
        result.created += 1
        result.mapping[original.id] = copied
        existing[copied.id] = copied
        result.destination_ids.add(copied.id)
        taken.add(copied.name.casefold())
        occupied[copied.animated] += 1
        number += 1
    return result
