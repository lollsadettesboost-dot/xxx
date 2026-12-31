"""Build a sendable snapshot of a Discord webhook message."""
import asyncio
import io
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import aiohttp
import discord

from utils.public_fetch import fetch_public, validate_url

CDN_HOSTS = {'cdn.discordapp.com', 'media.discordapp.net'}
WEBHOOK_URL = re.compile(
    r'https?://(?:[a-z0-9-]+\.)*(?:discord\.com|discordapp\.com)'
    r'(?::\d+)?/api/(?:v\d+/)?webhooks/[^\s<>()\]\[\x27"]+', re.I,
)
EMOJI_TAG = re.compile(r'<a?:(?P<name>[A-Za-z0-9_]{2,32}):(?P<id>[0-9]{1,20})>')
EMOJI_PATH = re.compile(r'^/emojis/([0-9]{1,20})\.(gif|png|webp|jpe?g)$', re.I)
EMOJI_CDN_URL = re.compile(
    r'https?://(?:cdn\.discordapp\.com|media\.discordapp\.net)/emojis/[0-9]{1,20}'
    r'\.(?:gif|png|webp|jpe?g)(?:\?[^\s<>()\[\]\x27"\x60]*)?', re.I,
)
API_WEBHOOK_PATH = re.compile(r'^/api/(?:v\d+/)?webhooks(?:/|$)', re.I)


def clean_text(text):
    return WEBHOOK_URL.sub('[webhook URL removed]', text)


def public_url(value):
    if not isinstance(value, str):
        return None
    try:
        validate_url(value)
        url = urlsplit(value)
        if url.scheme != 'https':
            return None
        if API_WEBHOOK_PATH.match(unquote(url.path)) or WEBHOOK_URL.search(unquote(value)):
            return None
    except ValueError:
        return None
    return value


def attachment_path(url):
    if public_url(url):
        parsed = urlsplit(url)
        if parsed.hostname in CDN_HOSTS and parsed.path.startswith('/attachments/'):
            return parsed.path
    return None


def component_media(components):
    for component in components:
        kind = component.get('type')
        if kind == 11:
            yield component['media']
        elif kind == 12:
            yield from (item['media'] for item in component.get('items', []))
        elif kind == 13:
            yield component['file']
        elif kind in (9, 17):
            yield from component_media(component.get('components', []))
            if kind == 9 and (accessory := component.get('accessory')):
                yield from component_media([accessory])


class StaticWebhookLayout(discord.ui.LayoutView):
    """A serialized Discord layout with no custom IDs or dispatchable items."""

    def __init__(self, components, *, v2):
        super().__init__(timeout=None)
        self.snapshot = components
        self.v2 = v2

    def to_components(self):
        return self.snapshot

    def has_components_v2(self):
        return self.v2


class WebhookSnapshot:
    def __init__(self, emoji_map=None, target_emoji_ids=None):
        self.emoji_map = emoji_map or {}
        self.target_emoji_ids = target_emoji_ids
        self.files = []
        self.adjusted = False
        self.uploads = {}
        self.attachment_names = set()
        self.options = {'allowed_mentions': discord.AllowedMentions.none(), 'wait': True}

    def link_url(self, value):
        safe = public_url(value)
        if safe is None:
            return None
        parsed = urlsplit(safe)
        if parsed.hostname in CDN_HOSTS and (match := EMOJI_PATH.fullmatch(parsed.path)):
            original = int(match[1])
            emoji = self.emoji_map.get(original)
            if emoji is not None:
                return parsed._replace(path=f'/emojis/{emoji.id}.{match[2]}').geturl()
            if self.target_emoji_ids is not None and original not in self.target_emoji_ids:
                self.adjusted = True
                return None
        return safe

    def media_url(self, value, *, attachment_required=False):
        if not isinstance(value, str):
            self.adjusted = True
            return None
        path = attachment_path(value)
        if path in self.uploads:
            return 'attachment://' + self.uploads[path]
        if value.startswith('attachment://'):
            if value[13:] in self.attachment_names:
                return value
        elif not attachment_required and path is None:
            if safe := self.link_url(value):
                return safe
        self.adjusted = True
        return None

    def text(self, value):
        cleaned = clean_text(value)
        self.adjusted |= cleaned != value

        def replace(match):
            ident = int(match['id'])
            emoji = self.emoji_map.get(ident)
            if emoji is not None:
                return f'<{"a" if emoji.animated else ""}:{emoji.name}:{emoji.id}>'
            if self.target_emoji_ids is not None and ident not in self.target_emoji_ids:
                self.adjusted = True
                return f':{match["name"]}:'
            return match[0]

        if self.emoji_map or self.target_emoji_ids is not None:
            cleaned = EMOJI_TAG.sub(replace, cleaned)
            cleaned = EMOJI_CDN_URL.sub(lambda match: self.link_url(match[0]) or '[emoji unavailable]', cleaned)
        return cleaned

    def component(self, original):
        kind = original.get('type')
        if kind == 10 and isinstance(original.get('content'), str):
            return [{'type': kind, 'content': self.text(original['content'])}]
        if kind == 14:
            return [{key: original[key] for key in ('type', 'divider', 'spacing') if key in original}]
        if kind in (1, 9, 17):
            children = [item for child in original.get('components', []) for item in self.component(child)]
            if not children:
                return []
            if kind == 9:
                accessory = self.component(original.get('accessory') or {})
                if not accessory:
                    self.adjusted = True
                    return children
                return [{'type': kind, 'components': children, 'accessory': accessory[0]}]
            result = {'type': kind, 'components': children}
            if kind == 17:
                result.update({key: original[key] for key in ('accent_color', 'spoiler') if key in original})
            return [result]
        if kind == 2 and original.get('style') == 5 and (url := self.link_url(original.get('url'))):
            button = {'type': kind, 'style': 5, 'url': url, 'disabled': bool(original.get('disabled', False))}
            if label := original.get('label'):
                button['label'] = self.text(label)
            if emoji := original.get('emoji'):
                # A custom emoji from another server may not be usable by this webhook.
                if not emoji.get('id') and emoji.get('name'):
                    button['emoji'] = {'name': emoji['name']}
                elif (str(emoji.get('id')).isdigit() and
                      (mapped := self.emoji_map.get(int(emoji['id']))) is not None):
                    button['emoji'] = {'id': str(mapped.id), 'name': mapped.name, 'animated': mapped.animated}
                elif (self.target_emoji_ids is not None and str(emoji.get('id')).isdigit() and
                      int(emoji['id']) in self.target_emoji_ids):
                    button['emoji'] = {key: emoji[key] for key in ('id', 'name', 'animated') if key in emoji}
                else:
                    self.adjusted = True
            if not button.get('emoji') and not button.get('label'):
                button['label'] = 'Link'
            return [button]
        if kind in (11, 12, 13):
            def media(item, field):
                url = self.media_url(item.get(field, {}).get('url'), attachment_required=kind == 13)
                if not url:
                    return None
                result = {field: {'url': url}, 'spoiler': bool(item.get('spoiler', False))}
                if kind != 13 and item.get('description'):
                    result['description'] = self.text(item['description'])
                return result

            if kind == 12:
                items = [value for item in original.get('items', []) if (value := media(item, 'media'))]
                return [{'type': kind, 'items': items}] if items else []
            item = media(original, 'file' if kind == 13 else 'media')
            return [{'type': kind, **item}] if item else []
        self.adjusted = True
        return []

    def embed(self, original):
        result = {k: original[k] for k in ('color', 'timestamp') if k in original}
        for field in ('title', 'description'):
            if value := original.get(field):
                result[field] = self.text(value)
        if value := self.link_url(original.get('url')):
            result['url'] = value
        elif original.get('url'):
            self.adjusted = True
        for field in ('author', 'footer'):
            text_key = 'name' if field == 'author' else 'text'
            data = original.get(field, {})
            if label := data.get(text_key):
                item = {text_key: self.text(label)}
                if data.get('url') and (url := self.link_url(data['url'])):
                    item['url'] = url
                if data.get('icon_url') and (url := self.media_url(data['icon_url'])):
                    item['icon_url'] = url
                result[field] = item
        for field in ('thumbnail', 'image'):
            if field in original and (url := self.media_url(original[field].get('url'))):
                result[field] = {'url': url}
        if fields := original.get('fields'):
            result['fields'] = [{'name': self.text(f['name']), 'value': self.text(f['value']),
                                 'inline': f.get('inline', False)} for f in fields]
        if original.get('type', 'rich') != 'rich' or original.get('video') or original.get('provider'):
            self.adjusted = True
        # An automatic preview with no sendable fields is not a rich embed.
        return discord.Embed.from_dict({'type': 'rich', **result}) if len(result.keys() - {'color', 'timestamp', 'url'}) else None

    @classmethod
    async def build(cls, message, *, limit, timeout, download=fetch_public, emoji_map=None, target_emoji_ids=None):
        snapshot = cls(emoji_map, target_emoji_ids)
        try:
            await snapshot.populate(message, limit=limit, timeout=timeout, download=download)
            return snapshot
        except BaseException:
            snapshot.close()
            raise

    async def populate(self, message, *, limit, timeout, download):
        remaining = limit
        for attachment in message.attachments:
            path = attachment_path(attachment.url)
            if len(self.files) >= 10 or path is None or not 0 <= attachment.size <= remaining or remaining == 0:
                self.adjusted = True
                continue
            try:
                data = await download(attachment.url, limit=remaining, timeout_seconds=timeout)
            except (aiohttp.ClientError, OSError, ValueError, asyncio.TimeoutError):
                self.adjusted = True
                continue
            filename = PurePosixPath(attachment.filename).name.replace('\\', '_')
            while filename in self.attachment_names:
                filename = f'{attachment.id}_{filename}'
            file = discord.File(io.BytesIO(data), filename=filename,
                                description=self.text(attachment.description) if attachment.description else None)
            self.attachment_names.add(file.filename)
            self.uploads[path] = file.filename
            self.files.append(file)
            remaining -= len(data)

        v2 = message.flags.components_v2
        raw_components = [comp.to_dict() for comp in message.components]
        raw_embeds = [] if v2 else [embed.to_dict() for embed in message.embeds]
        media = [embed[field] for embed in raw_embeds for field in ('image', 'thumbnail') if field in embed]
        media.extend(component_media(raw_components))
        await self.upload_referenced_media(media, remaining=remaining, timeout=timeout, download=download)
        components = [item for comp in raw_components for item in self.component(comp)]
        if components:
            self.options['view'] = StaticWebhookLayout(components, v2=v2)
        elif v2 and self.files:
            self.options['view'] = StaticWebhookLayout(
                [{'type': 13, 'file': {'url': 'attachment://' + file.filename}} for file in self.files], v2=True)
        if not v2:
            if message.content:
                self.options['content'] = self.text(message.content)
            embeds = [embed for value in raw_embeds if (embed := self.embed(value)) is not None]
            if embeds:
                self.options['embeds'] = embeds
            if message.flags.suppress_embeds:
                self.options['suppress_embeds'] = True
        if self.files:
            self.options['files'] = self.files
        if not any(key in self.options for key in ('view', 'content', 'embeds', 'files')):
            self.adjusted = True
            self.options['content'] = '[No replayable content in this webhook message.]'

        if (author := message.author) is not None:
            if name := getattr(author, 'display_name', None):
                self.options['username'] = self.text(name)[:80]
            if avatar := public_url(getattr(getattr(author, 'display_avatar', None), 'url', None)):
                self.options['avatar_url'] = avatar

    async def upload_referenced_media(self, media, *, remaining, timeout, download):
        attempted = set()
        for item in media:
            if len(self.files) >= 10 or remaining <= 0:
                break
            url = item.get('url')
            path = attachment_path(url)
            if path is None or path in self.uploads:
                continue
            # Embeds can reference CDN files attached to a different message.
            for candidate in (url, item.get('proxy_url')):
                if len(attempted) >= 20:
                    return
                if candidate in attempted or attachment_path(candidate) != path:
                    continue
                attempted.add(candidate)
                try:
                    data = await download(candidate, limit=remaining, timeout_seconds=timeout)
                except (aiohttp.ClientError, OSError, ValueError, asyncio.TimeoutError):
                    continue
                filename = re.sub(r'[^a-zA-Z0-9_.-]', '_', unquote(PurePosixPath(path).name))
                filename = re.sub(r'^(?:SPOILER_)+', 'SPOILER_', filename)
                stem = PurePosixPath(filename).stem[:80].strip('.') or 'media'
                suffix = PurePosixPath(filename).suffix[:12]
                filename = stem + suffix
                while filename in self.attachment_names:
                    stem += '_'
                    filename = stem + suffix
                file = discord.File(io.BytesIO(data), filename=filename)
                self.files.append(file)
                self.attachment_names.add(file.filename)
                self.uploads[path] = file.filename
                remaining -= len(data)
                break

    def close(self):
        for upload in self.files:
            upload.close()
