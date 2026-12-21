"""Public lookup and entertainment services used by source commands."""
import asyncio
import datetime
import html
import io
import json
import os
import random
import re
from urllib.parse import quote, urlencode, urlsplit

import aiohttp
import discord
import qrcode
from PIL import Image, UnidentifiedImageError
from discord import ui
from discord.ext import commands

from utils.public_fetch import fetch_public
from utils import emojis as E
from utils.ui import ACCENT, box, error, sep

LANGUAGES = {'afrikaans': 'af', 'albanian': 'sq', 'arabic': 'ar', 'bengali': 'bn', 'bulgarian': 'bg',
             'catalan': 'ca', 'chinese': 'zh', 'croatian': 'hr', 'czech': 'cs', 'danish': 'da',
             'dutch': 'nl', 'english': 'en', 'estonian': 'et', 'filipino': 'tl', 'finnish': 'fi',
             'french': 'fr', 'german': 'de', 'greek': 'el', 'hebrew': 'he', 'hindi': 'hi',
             'hungarian': 'hu', 'icelandic': 'is', 'indonesian': 'id', 'italian': 'it',
             'japanese': 'ja', 'korean': 'ko', 'latvian': 'lv', 'lithuanian': 'lt', 'malay': 'ms',
             'norwegian': 'no', 'persian': 'fa', 'polish': 'pl', 'portuguese': 'pt', 'romanian': 'ro',
             'russian': 'ru', 'serbian': 'sr', 'slovak': 'sk', 'slovenian': 'sl', 'spanish': 'es',
             'swahili': 'sw', 'swedish': 'sv', 'tamil': 'ta', 'thai': 'th', 'turkish': 'tr',
             'ukrainian': 'uk', 'urdu': 'ur', 'vietnamese': 'vi'}


class ImageSearchView(ui.LayoutView):
    def __init__(self, owner_id, query, urls, index=0):
        super().__init__(timeout=300)
        self.owner_id, self.query, self.urls, self.index = owner_id, query, urls, index
        title = discord.utils.escape_mentions(discord.utils.escape_markdown(query[:150]))
        controls = ui.ActionRow()
        for step, emoji in ((-1, E.UI_PREVIOUS), (1, E.UI_NEXT)):
            control = ui.Button(emoji=emoji, style=discord.ButtonStyle.secondary,
                                disabled=not 0 <= index + step < len(urls))
            async def turn(interaction, direction=step):
                await interaction.response.edit_message(view=ImageSearchView(owner_id, query, urls, index + direction))
            control.callback = turn
            controls.add_item(control)
        listing = ui.Button(emoji=E.UI_RETURN, style=discord.ButtonStyle.secondary)
        listing.callback = self.show_list
        close = ui.Button(emoji=E.UI_CLOSE, style=discord.ButtonStyle.danger)
        close.callback = self.close
        controls.add_item(listing)
        controls.add_item(close)
        self.add_item(ui.Container(ui.TextDisplay(f'### Image result {index + 1} for: {title}'),
                                   ui.MediaGallery(discord.MediaGalleryItem(media=urls[index])),
                                   ui.TextDisplay(f'-# Page {index + 1} of {len(urls)} · DuckDuckGo'),
                                   controls, accent_colour=ACCENT))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message('This menu belongs to the person who searched.', ephemeral=True)
            return False
        return True

    async def show_list(self, interaction):
        text = '\n'.join(f'[{index}]({url.replace(")", "%29")})' for index, url in enumerate(self.urls, 1))
        await interaction.response.send_message(view=box(ui.TextDisplay(f'### Image results\n{text}')), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def close(self, interaction):
        await interaction.response.defer()
        await interaction.message.delete()


class BibleView(ui.LayoutView):
    """A passage and an owned control for another random verse."""
    def __init__(self, cog, owner_id, data):
        super().__init__(timeout=300)
        self.cog, self.owner_id = cog, owner_id
        title = discord.utils.escape_mentions(discord.utils.escape_markdown(str(data.get('reference') or 'Bible')[:200]))
        content = discord.utils.escape_mentions(str(data.get('text') or '')[:3000])
        translation = discord.utils.escape_mentions(discord.utils.escape_markdown(str(data.get('translation_name') or '')[:100]))
        passage = f'### {title}\n{content}' + (f'\n-# {translation}' if translation else '')
        another = ui.Button(label='Another verse', style=discord.ButtonStyle.secondary)
        another.callback = self.another
        buttons = [another]
        verses = data.get('verses')
        verse = verses[0] if isinstance(verses, list) and verses and isinstance(verses[0], dict) else {}
        if isinstance(verse.get('book_name'), str) and isinstance(verse.get('chapter'), int):
            chapter = quote(f"{verse['book_name']} {verse['chapter']}", safe='')
            buttons.append(ui.Button(label='Chapter', url=f'https://www.biblegateway.com/passage/?search={chapter}',
                                     style=discord.ButtonStyle.link))
        self.add_item(ui.Container(ui.TextDisplay(passage), sep(), ui.ActionRow(*buttons), accent_colour=ACCENT))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    async def another(self, interaction):
        await interaction.response.defer()
        data = await self.cog.get_object('https://bible-api.com/', {'random': 'verse'})
        if not data.get('text'):
            return await interaction.followup.send('A verse is unavailable right now.', ephemeral=True)
        await interaction.message.edit(view=BibleView(self.cog, self.owner_id, data),
                                       allowed_mentions=discord.AllowedMentions.none())


class WeatherView(ui.LayoutView):
    def __init__(self, owner_id, text, forecasts, *, icon=None, expanded=False):
        super().__init__(timeout=600)
        self.owner_id, self.text, self.forecasts, self.icon, self.expanded = owner_id, text, forecasts, icon, expanded
        header = ui.TextDisplay(text)
        if icon:
            header = ui.Section(header, accessory=ui.Thumbnail(media=icon))
        children = [header]
        if forecasts:
            toggle = ui.Button(emoji=E.UI_COLLAPSE if expanded else E.UI_EXPAND, style=discord.ButtonStyle.secondary)
            toggle.callback = self.toggle
            children.append(ui.Section(ui.TextDisplay('**Next days**\n-# View the forecast'), accessory=toggle))
            if expanded:
                children.append(ui.TextDisplay('\n'.join(forecasts)))
        children.append(ui.TextDisplay('-# From [wttr.in](https://wttr.in/)'))
        self.add_item(ui.Container(*children, accent_colour=ACCENT))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            return False
        return True

    async def toggle(self, interaction):
        await interaction.response.edit_message(view=WeatherView(self.owner_id, self.text, self.forecasts,
                                                                icon=self.icon, expanded=not self.expanded),
                                                allowed_mentions=discord.AllowedMentions.none())


LOL_REGIONS = {'na1': 'americas', 'br1': 'americas', 'la1': 'americas', 'la2': 'americas',
               'euw1': 'europe', 'eun1': 'europe', 'tr1': 'europe', 'ru': 'europe', 'me1': 'europe',
               'kr': 'asia', 'jp1': 'asia', 'oc1': 'sea', 'ph2': 'sea', 'sg2': 'sea',
               'th2': 'sea', 'tw2': 'sea', 'vn2': 'sea'}
VAL_REGIONS = {'eu': 'europe', 'na': 'americas', 'br': 'americas', 'latam': 'americas',
               'ap': 'asia', 'kr': 'asia'}


def riot_query(query, regions, default):
    parts = query.strip().rsplit(maxsplit=1)
    region = parts[-1].lower() if len(parts) == 2 and parts[-1].lower() in regions else default
    riot_id = parts[0] if len(parts) == 2 and parts[-1].lower() in regions else query.strip()
    if '#' not in riot_id:
        raise ValueError('Use a Riot ID in the form name#tag.')
    name, tag = riot_id.rsplit('#', 1)
    if not name.strip() or not tag.strip() or len(name) > 100 or len(tag) > 20:
        raise ValueError('Use a valid Riot ID in the form name#tag.')
    return name.strip(), tag.strip(), region, regions[region]


class ExternalTools(commands.Cog):
    def __init__(self):
        self.session = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12), headers={'User-Agent': 'LiabilityBot/1.0'})

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    async def read_response(self, response):
        if response.status != 200 or (response.content_length and response.content_length > 1_000_000):
            return None
        body = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            body.extend(chunk)
            if len(body) > 1_000_000:
                return None
        return json.loads(body)

    async def get_json(self, url, params=None, *, headers=None):
        try:
            async with self.session.get(url, params=params, headers=headers, allow_redirects=False) as response:
                return await self.read_response(response)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def post_json(self, url, payload):
        try:
            async with self.session.post(url, json=payload, allow_redirects=False) as response:
                return await self.read_response(response)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def get_object(self, url, params=None, *, headers=None):
        value = await self.get_json(url, params, headers=headers) if headers is not None else await self.get_json(url, params)
        return value if isinstance(value, dict) else {}

    async def text(self, ctx, title, content):
        if not content:
            return await ctx.send(view=error('The service did not return a result.'))
        await ctx.send(view=box(ui.TextDisplay(f'### {title}\n{str(content)[:3400]}')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='ocr')
    async def ocr(self, ctx, url: str = None):
        """Extract text from an attached or linked image with OCR.space."""
        if ctx.message.attachments:
            url = ctx.message.attachments[0].url
        reference = ctx.message.reference and ctx.message.reference.resolved
        if not url and isinstance(reference, discord.Message) and reference.attachments:
            url = reference.attachments[0].url
        if not url:
            return await ctx.send(view=error('Attach an image or provide an image URL.'))
        try:
            data = await fetch_public(url, limit=5_000_000)
            with Image.open(io.BytesIO(data)) as picture:
                formats = {'PNG': ('png', 'image/png'), 'JPEG': ('jpg', 'image/jpeg'), 'GIF': ('gif', 'image/gif')}
                if picture.format not in formats or picture.width * picture.height > 16_000_000:
                    return await ctx.send(view=error('Choose a PNG, JPEG or GIF image up to 16 megapixels.'))
                extension, content_type = formats[picture.format]
            form = aiohttp.FormData()
            form.add_field('file', data, filename=f'image.{extension}', content_type=content_type)
            key = os.getenv('OCR_SPACE_KEY', '').strip() or 'helloworld'
            async with self.session.post('https://api.ocr.space/parse/image', data=form, headers={'apikey': key},
                                         timeout=aiohttp.ClientTimeout(total=30), allow_redirects=False) as response:
                result = await self.read_response(response)
            entries = result.get('ParsedResults') if isinstance(result, dict) else None
            text = '\n'.join(str(item.get('ParsedText', '')).strip() for item in entries
                             if isinstance(item, dict)).strip() if isinstance(entries, list) else ''
        except (aiohttp.ClientError, TimeoutError, ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
            return await ctx.send(view=error('Could not read the image or reach the OCR service.'))
        await self.text(ctx, 'OCR Result', text)

    async def image(self, ctx, title, url, description=''):
        if not isinstance(url, str) or not url.startswith('https://'):
            return await ctx.send(view=error('The service did not return an image.'))
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.TextDisplay(f'### {title}' + (f'\n{str(description)[:1000]}' if description else '')),
                                   ui.MediaGallery(discord.MediaGalleryItem(media=url)), accent_colour=ACCENT))
        await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='bible')
    async def bible(self, ctx, *, reference: str = None):
        """Look up a Bible passage, or show a random verse."""
        if reference:
            data = await self.get_object(f'https://bible-api.com/{quote(reference[:200], safe="")}')
        else:
            data = await self.get_object('https://bible-api.com/', {'random': 'verse'})
        if not data.get('text'):
            return await ctx.send(view=error('The service did not return a result.'))
        owner_id = getattr(getattr(ctx, 'author', None), 'id', None)
        await ctx.send(view=BibleView(self, owner_id, data), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='quran')
    async def quran(self, ctx, reference: str):
        """Look up a Quran verse by reference."""
        data = await self.get_object(f'https://api.alquran.cloud/v1/ayah/{quote(reference[:80], safe="")}/en.asad')
        verse = data.get('data') if isinstance(data.get('data'), dict) else {}
        surah = verse.get('surah') if isinstance(verse.get('surah'), dict) else {}
        title = f"Surah {surah.get('englishName', '')} {verse.get('numberInSurah', '')}".strip()
        await self.text(ctx, title or 'Quran', verse.get('text'))

    @commands.command(name='fortnite')
    async def fortnite(self, ctx, *, username: str):
        """Look up public Fortnite battle royale stats."""
        key = os.getenv('FORTNITE_API_KEY', '').strip()
        if not key:
            return await ctx.send(view=error('A Fortnite API key must be configured first.'))
        data = await self.get_object('https://fortnite-api.com/v2/stats/br/v2', {'name': username[:100]}, headers={'Authorization': key})
        player = data.get('data') if isinstance(data.get('data'), dict) else {}
        account = player.get('account') if isinstance(player.get('account'), dict) else {}
        stats = player.get('stats') if isinstance(player.get('stats'), dict) else {}
        all_stats = stats.get('all') if isinstance(stats.get('all'), dict) else {}
        overall = all_stats.get('overall') if isinstance(all_stats.get('overall'), dict) else {}
        if not overall:
            return await ctx.send(view=error('Player stats were not available.'))
        name = discord.utils.escape_markdown(str(account.get('name') or username))[:100]
        await self.text(ctx, name, f"**Wins:** {overall.get('wins', 0)}\n**K/D:** {overall.get('kd', 0)}\n**Matches:** {overall.get('matches', 0)}")

    async def riot_account(self, name, tag, routing, key):
        url = f'https://{routing}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{quote(name, safe="")}/{quote(tag, safe="")}'
        data = await self.get_json(url, headers={'X-Riot-Token': key})
        return data if isinstance(data, dict) and isinstance(data.get('puuid'), str) and len(data['puuid']) <= 200 else None

    @commands.command(name='league', extras={'usage': 'league <name#tag> [region]'})
    async def league(self, ctx, *, query: str):
        """Look up a League of Legends profile and ranked queues by Riot ID."""
        key = os.getenv('RIOT_API_KEY', '').strip()
        if not key:
            return await ctx.send(view=error('A Riot API key must be configured first.'))
        try:
            name, tag, platform, routing = riot_query(query, LOL_REGIONS, 'euw1')
        except ValueError as exc:
            return await ctx.send(view=error(str(exc)))
        account = await self.riot_account(name, tag, routing, key)
        if not account:
            return await ctx.send(view=error('Riot account not found or the Riot API is unavailable.'))
        puuid = quote(account['puuid'], safe='')
        headers = {'X-Riot-Token': key}
        summoner, ranks = await asyncio.gather(
            self.get_json(f'https://{platform}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{puuid}', headers=headers),
            self.get_json(f'https://{platform}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}', headers=headers))
        if not isinstance(summoner, dict):
            return await ctx.send(view=error('League profile unavailable for that region or API key.'))
        lines = [f'**Region:** {platform.upper()}', f'**Level:** {summoner.get("summonerLevel", "Unknown")}']
        if isinstance(ranks, list):
            for item in ranks[:5]:
                if isinstance(item, dict):
                    fields = [str(item.get(field, '?')) for field in ('queueType', 'tier', 'rank', 'leaguePoints', 'wins', 'losses')]
                    queue, tier, rank, points, wins, losses = (discord.utils.escape_markdown(field[:60]) for field in fields)
                    lines.append(f'**{queue}:** {tier} {rank} · {points} LP · {wins}W/{losses}L')
            if not ranks:
                lines.append('No ranked entries.')
        else:
            lines.append('Ranked entries unavailable.')
        await self.text(ctx, discord.utils.escape_markdown(f'{name}#{tag}')[:150], '\n'.join(lines))

    @commands.command(name='valorant', aliases=['val'], extras={'usage': 'valorant <name#tag> [region]'})
    async def valorant(self, ctx, *, query: str):
        """Show the latest accessible Valorant match for a Riot ID."""
        key = os.getenv('RIOT_API_KEY', '').strip()
        if not key:
            return await ctx.send(view=error('A Riot API key with Valorant access must be configured first.'))
        try:
            name, tag, platform, routing = riot_query(query, VAL_REGIONS, 'eu')
        except ValueError as exc:
            return await ctx.send(view=error(str(exc)))
        account = await self.riot_account(name, tag, routing, key)
        if not account:
            return await ctx.send(view=error('Riot account not found or the Riot API is unavailable.'))
        puuid, headers = account['puuid'], {'X-Riot-Token': key}
        matches = await self.get_json(f'https://{platform}.api.riotgames.com/val/match/v1/matchlists/by-puuid/{quote(puuid, safe="")}', headers=headers)
        if not isinstance(matches, dict) or not isinstance(matches.get('history'), list):
            return await ctx.send(view=error('Valorant match history is unavailable; the API key may lack access or the region may be incorrect.'))
        history = matches['history']
        lines = [f'**Region:** {platform.upper()}']
        if not history:
            lines.append('No accessible recent matches.')
        elif isinstance(history[0], dict) and isinstance(history[0].get('matchId'), str):
            match_id = quote(history[0]['matchId'][:200], safe='')
            match = await self.get_json(f'https://{platform}.api.riotgames.com/val/match/v1/matches/{match_id}', headers=headers)
            players = match.get('players') if isinstance(match, dict) else None
            player = next((item for item in players if isinstance(item, dict) and item.get('puuid') == puuid), None) if isinstance(players, list) else None
            stats = player.get('stats') if isinstance(player, dict) and isinstance(player.get('stats'), dict) else None
            if stats and all(isinstance(stats.get(field), int) for field in ('kills', 'deaths', 'assists')):
                lines.append(f'**Latest match:** {stats["kills"]} kills · {stats["deaths"]} deaths · {stats["assists"]} assists')
            else:
                lines.append('Latest match details unavailable.')
        else:
            lines.append('Latest match details unavailable.')
        await self.text(ctx, discord.utils.escape_markdown(f'{name}#{tag}')[:150], '\n'.join(lines))

    @commands.command(name='kicklive')
    async def kicklive(self, ctx, channel: str):
        """Check whether a Kick channel is live."""
        data = await self.get_object(f'https://kick.com/api/v2/channels/{quote(channel[:100], safe="")}')
        if not data:
            return await ctx.send(view=error('Channel not found or Kick is unavailable.'))
        stream = data.get('livestream') if isinstance(data.get('livestream'), dict) else None
        title = str(stream.get('session_title') or '')[:300] if stream else ''
        await self.text(ctx, discord.utils.escape_markdown(channel[:100]), f'🔴 **LIVE** — {title}' if stream else '⚫ Offline')

    @commands.command(name='joke')
    async def joke(self, ctx):
        """Get a random joke."""
        data = await self.get_object('https://official-joke-api.appspot.com/random_joke')
        setup, punchline = data.get('setup'), data.get('punchline')
        if setup and punchline:
            result = f'**{setup}**\n||{punchline}||'
        else:
            fallback = await self.get_object('https://v2.jokeapi.dev/joke/Any', {'safe-mode': ''})
            if fallback.get('type') == 'single':
                result = fallback.get('joke')
            elif fallback.get('setup') and fallback.get('delivery'):
                result = f"**{fallback['setup']}**\n||{fallback['delivery']}||"
            else:
                result = None
        await self.text(ctx, 'Joke', result)

    @commands.command(name='fact')
    async def fact(self, ctx):
        """Get a random fact."""
        data = await self.get_object('https://uselessfacts.jsph.pl/api/v2/facts/random', {'language': 'en'})
        await self.text(ctx, 'Fact', data.get('text'))

    @commands.command(name='catfact')
    async def catfact(self, ctx):
        """Get a random cat fact."""
        data = await self.get_object('https://catfact.ninja/fact')
        await self.text(ctx, 'Cat Fact', data.get('fact'))

    @commands.command(name='dogfact')
    async def dogfact(self, ctx):
        """Get a random dog fact."""
        data = await self.get_object('https://dogapi.dog/api/facts')
        facts = data.get('facts') if isinstance(data.get('facts'), list) else []
        await self.text(ctx, 'Dog Fact', facts[0] if facts else None)

    @commands.command(name='cat')
    async def cat(self, ctx):
        """Get a random cat image."""
        data = await self.get_json('https://api.thecatapi.com/v1/images/search') or []
        await self.image(ctx, 'Cat', data[0].get('url') if isinstance(data, list) and data and isinstance(data[0], dict) else None)

    @commands.command(name='dog')
    async def dog(self, ctx):
        """Get a random dog image."""
        data = await self.get_object('https://dog.ceo/api/breeds/image/random')
        await self.image(ctx, 'Dog', data.get('message'))

    @commands.command(name='fox')
    async def fox(self, ctx):
        """Get a random fox image."""
        data = await self.get_object('https://randomfox.ca/floof/')
        await self.image(ctx, 'Fox', data.get('image'))

    @commands.command(name='duck')
    async def duck(self, ctx):
        """Get a random duck image."""
        data = await self.get_object('https://random-d.uk/api/v2/random')
        url = data.get('url')
        if isinstance(url, str) and url.startswith('http://random-d.uk/'):
            url = 'https://' + url[len('http://'):]
        await self.image(ctx, 'Duck', url)

    @commands.command(name='panda')
    async def panda(self, ctx):
        """Get a random panda image and fact."""
        data = await self.get_object('https://some-random-api.com/animal/panda')
        if data.get('image'):
            return await self.image(ctx, 'Panda', data.get('image'), data.get('fact') or '')
        fallback = await self.get_object('https://commons.wikimedia.org/w/api.php', {
            'action': 'query', 'generator': 'search', 'gsrsearch': 'filetype:bitmap giant panda',
            'gsrnamespace': '6', 'gsrlimit': '10', 'prop': 'imageinfo', 'iiprop': 'url|extmetadata', 'format': 'json'})
        query = fallback.get('query') if isinstance(fallback.get('query'), dict) else {}
        pages = query.get('pages') if isinstance(query.get('pages'), dict) else {}
        choices = []
        for page in pages.values():
            if not isinstance(page, dict) or not page.get('imageinfo'):
                continue
            info = page['imageinfo'][0]
            if not isinstance(info, dict):
                continue
            meta = info.get('extmetadata') if isinstance(info.get('extmetadata'), dict) else {}
            if (isinstance(info.get('url'), str) and info['url'].startswith('https://') and
                isinstance(info.get('descriptionurl'), str) and info['descriptionurl'].startswith('https://commons.wikimedia.org/') and
                isinstance(meta.get('Artist'), dict) and isinstance(meta.get('LicenseShortName'), dict)):
                choices.append(info)
        if not choices:
            return await self.image(ctx, 'Panda', None)
        info = random.choice(choices)
        meta = info['extmetadata']
        clean = lambda text: discord.utils.escape_markdown(html.unescape(re.sub(r'<[^>]*>', '', str(text))))[:180]
        author = clean(meta['Artist'].get('value', 'Unknown'))
        license_name = clean(meta['LicenseShortName'].get('value', 'Unknown'))
        license_data = meta.get('LicenseUrl') if isinstance(meta.get('LicenseUrl'), dict) else {}
        license_url = license_data.get('value', '')
        license_text = f'[{license_name}]({license_url})' if isinstance(license_url, str) and license_url.startswith('https://creativecommons.org/') else license_name
        description = f'Image: {author} · {license_text} · [Source]({info["descriptionurl"]})'
        await self.image(ctx, 'Panda', info['url'], description)

    @commands.command(name='meme')
    async def meme(self, ctx):
        """Get a random meme."""
        for _ in range(3):
            data = await self.get_object('https://meme-api.com/gimme')
            if not data.get('nsfw') or (ctx.guild and getattr(ctx.channel, 'is_nsfw', lambda: False)()):
                break
        if data.get('nsfw') and not (ctx.guild and getattr(ctx.channel, 'is_nsfw', lambda: False)()):
            return await ctx.send(view=error('No suitable meme was returned.'))
        await self.image(ctx, str(data.get('title') or 'Meme')[:256], data.get('url'), f"r/{data.get('subreddit', 'unknown')}")

    @commands.command(name='translate', extras={'usage': 'translate <language> <text>'})
    async def translate(self, ctx, language: str, *, text: str):
        """Translate English text into another language."""
        await self.translate_text(ctx, language, text)

    async def translate_text(self, ctx, language, text):
        value = language.strip().lower()
        code = LANGUAGES.get(value, value)
        if not re.fullmatch(r'[a-z]{2}(?:-[a-z]{2,4})?', code):
            return await ctx.send(view=error('That language is not supported. Use a language name or code.'))
        data = await self.get_object('https://api.mymemory.translated.net/get', {'q': text[:2000], 'langpair': f'en|{code}'})
        if data.get('responseStatus', 200) != 200:
            return await ctx.send(view=error('The translation service could not translate that text.'))
        result = data.get('responseData') if isinstance(data.get('responseData'), dict) else {}
        translated = result.get('translatedText')
        if not isinstance(translated, str) or not translated.strip():
            return await ctx.send(view=error('The translation service did not return a result.'))
        label = next((name for name, lang in LANGUAGES.items() if lang == code), code)
        rendered = discord.utils.escape_mentions(translated[:3000])
        await ctx.send(view=box(ui.TextDisplay(rendered), sep(), ui.TextDisplay(f'-# 🌐 english to {label}')),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='crypto', extras={'usage': 'crypto <coin>'})
    async def crypto(self, ctx, coin: str):
        """Show a cryptocurrency price in US dollars."""
        aliases = {'btc':'bitcoin', 'eth':'ethereum', 'sol':'solana', 'doge':'dogecoin', 'ltc':'litecoin',
                   'xrp':'ripple', 'ada':'cardano', 'bnb':'binancecoin'}
        coin = aliases.get(coin.lower(), coin.lower())
        if not re.fullmatch(r'[a-z0-9-]{1,80}', coin):
            return await ctx.send(view=error('Enter a valid coin name.'))
        data = await self.get_object('https://api.coingecko.com/api/v3/simple/price',
                                     {'ids': coin, 'vs_currencies': 'usd', 'include_24hr_change': 'true'})
        info = data.get(coin) if isinstance(data.get(coin), dict) else {}
        if not isinstance(info.get('usd'), (int, float)):
            return await ctx.send(view=error('Coin price unavailable.'))
        change = info.get('usd_24h_change')
        description = f'**${info["usd"]:,.2f}**' + (f'\n24h: {change:+.2f}%' if isinstance(change, (int, float)) else '')
        await self.text(ctx, coin.upper(), description)

    @commands.command(name='pypi', extras={'usage': 'pypi <package>'})
    async def pypi(self, ctx, package: str):
        """Show information about a Python package."""
        if not re.fullmatch(r'[a-zA-Z0-9._-]{1,200}', package):
            return await ctx.send(view=error('Enter a valid package name.'))
        data = await self.get_object(f'https://pypi.org/pypi/{quote(package, safe="")}/json')
        info = data.get('info') if isinstance(data.get('info'), dict) else {}
        if not info:
            return await ctx.send(view=error('Package not found.'))
        name = discord.utils.escape_markdown(str(info.get('name') or package))
        value = f"{str(info.get('summary') or 'No description')[:300]}\nAuthor: {str(info.get('author') or 'Unknown')[:100]}\nLicense: {str(info.get('license') or 'Unknown')[:100]}"
        await self.text(ctx, f'{name} {str(info.get("version") or "")[:50]}', value)

    @commands.command(name='news')
    async def news(self, ctx):
        """Show the current Discord service status."""
        data = await self.get_object('https://discordstatus.com/api/v2/status.json')
        status = data.get('status') if isinstance(data.get('status'), dict) else {}
        await self.text(ctx, 'Discord Status', status.get('description'))

    @commands.group(name='google', invoke_without_command=True, case_insensitive=True, extras={'usage': 'google <query>'})
    async def google(self, ctx, *, query: str):
        """Create a Google search link."""
        await self.text(ctx, 'Search', 'https://www.google.com/search?' + urlencode({'q': query}))

    @google.command(name='translate', extras={'usage': 'google translate <language> <text>'})
    async def google_translate(self, ctx, language: str, *, text: str):
        """Translate English text into the chosen language."""
        await self.translate_text(ctx, language, text)

    @google.command(name='image', aliases=['images'], extras={'usage': 'google image <query>'})
    async def google_image(self, ctx, *, query: str):
        """Search for images and browse the results."""
        misc = ctx.bot.get_cog('Misc')
        if not misc:
            return await ctx.send(view=error('Image search is currently unavailable.'))
        try:
            results = await misc.ddg_images(query[:200])
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
            return await ctx.send(view=error('Image search is currently unavailable.'))
        urls = []
        for url in results:
            if not isinstance(url, str) or len(url) > 512:
                continue
            try:
                parsed = urlsplit(url)
            except ValueError:
                continue
            if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password and url not in urls:
                urls.append(url)
            if len(urls) == 5:
                break
        if not urls:
            return await ctx.send(view=error('No images found.'))
        await ctx.send(view=ImageSearchView(ctx.author.id, query, urls), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='soundcloud', aliases=['sc'], extras={'usage': 'soundcloud <query>'})
    async def soundcloud(self, ctx, *, query: str):
        """Create a SoundCloud search link."""
        await self.text(ctx, 'SoundCloud', 'https://soundcloud.com/search?' + urlencode({'q': query}))

    @commands.command(name='instagram', aliases=['ig'], extras={'usage': 'instagram <username>'})
    async def instagram(self, ctx, username: str):
        """Create an Instagram profile link."""
        await self.text(ctx, 'Instagram', 'https://www.instagram.com/' + quote(username.lstrip('@'), safe=''))

    @commands.command(name='tiktok', extras={'usage': 'tiktok <username>'})
    async def tiktok(self, ctx, username: str):
        """Create a TikTok profile link."""
        await self.text(ctx, 'TikTok', 'https://www.tiktok.com/@' + quote(username.lstrip('@'), safe=''))

    @commands.command(name='twitter', aliases=['x'], extras={'usage': 'twitter <username>'})
    async def twitter(self, ctx, username: str):
        """Create an X profile link."""
        await self.text(ctx, 'X', 'https://x.com/' + quote(username.lstrip('@'), safe=''))

    @commands.command(name='twitch', extras={'usage': 'twitch <username>'})
    async def twitch(self, ctx, username: str):
        """Create a Twitch profile link."""
        await self.text(ctx, 'Twitch', 'https://www.twitch.tv/' + quote(username.lstrip('@'), safe=''))

    @commands.command(name='weather', extras={'usage': 'weather <city>'})
    async def weather(self, ctx, *, city: str):
        """Show current weather for a city."""
        data = await self.get_object(f'https://wttr.in/{quote(city[:100], safe="")}', {'format': 'j1'})
        current = data.get('current_condition') if isinstance(data.get('current_condition'), list) else []
        area = data.get('nearest_area') if isinstance(data.get('nearest_area'), list) else []
        if not current or not area or not isinstance(current[0], dict) or not isinstance(area[0], dict):
            return await ctx.send(view=error('Weather data is unavailable.'))
        current, area = current[0], area[0]
        def first_value(source, key):
            items = source.get(key)
            return str(items[0].get('value', 'Unknown')) if isinstance(items, list) and items and isinstance(items[0], dict) else 'Unknown'
        def safe(value):
            value = '?' if value is None or value == '' else value
            return discord.utils.escape_mentions(discord.utils.escape_markdown(str(value)[:100]))

        location = safe(first_value(area, 'areaName'))
        region = safe(first_value(area, 'region'))
        country = safe(first_value(area, 'country'))
        condition = safe(first_value(current, 'weatherDesc'))
        text = (f'### {condition} in {location}\n-# {region}, {country}\n'
                f"## {safe(current.get('temp_C'))}°C · {safe(current.get('temp_F'))}°F")
        if current.get('FeelsLikeC') is not None:
            text += f"\nFeels like `{safe(current.get('FeelsLikeC'))}°C`"
        days = data.get('weather') if isinstance(data.get('weather'), list) else []
        today = days[0] if days and isinstance(days[0], dict) else {}
        if today.get('mintempC') is not None and today.get('maxtempC') is not None:
            text += f"\n**Today** `{safe(today['mintempC'])}°C` to `{safe(today['maxtempC'])}°C`"
            hourly = today.get('hourly') if isinstance(today.get('hourly'), list) else []
            chances = [int(item['chanceofrain']) for item in hourly if isinstance(item, dict)
                       and len(str(item.get('chanceofrain', ''))) <= 3
                       and str(item.get('chanceofrain', '')).isdigit() and int(item['chanceofrain']) <= 100]
            if chances:
                text += f', up to `{max(chances)}%` hourly rain chance'
        text += (f"\n**Wind** `{safe(current.get('windspeedKmph'))} km/h` · "
                 f"**Humidity** `{safe(current.get('humidity'))}%`")
        if current.get('visibility') is not None:
            text += f" · **Visibility** `{safe(current['visibility'])} km`"
        astronomy = today.get('astronomy') if isinstance(today.get('astronomy'), list) else []
        sun = astronomy[0] if astronomy and isinstance(astronomy[0], dict) else {}
        if sun.get('sunrise') and sun.get('sunset'):
            text += f"\n**Sunrise** `{safe(sun['sunrise'])}` · **Sunset** `{safe(sun['sunset'])}`"
        forecasts = []
        for day in days[1:3]:
            if not isinstance(day, dict) or day.get('mintempC') is None or day.get('maxtempC') is None:
                continue
            try:
                label = datetime.date.fromisoformat(day['date']).strftime('%A')
            except (KeyError, TypeError, ValueError):
                continue
            hours = day.get('hourly') if isinstance(day.get('hourly'), list) else []
            valid = [item for item in hours if isinstance(item, dict)]
            midday = next((item for item in valid if str(item.get('time')) == '1200'), valid[len(valid) // 2] if valid else {})
            detail = first_value(midday, 'weatherDesc')
            forecasts.append(f"**{label}** `{safe(day['mintempC'])}°C` to `{safe(day['maxtempC'])}°C` · {safe(detail)}")
        icon_value = first_value(current, 'weatherIconUrl')
        try:
            parsed = urlsplit(icon_value)
            icon = (icon_value if parsed.scheme == 'https' and parsed.hostname == 'cdn.worldweatheronline.com'
                    and not parsed.username and not parsed.password else None)
        except ValueError:
            icon = None
        owner_id = getattr(getattr(ctx, 'author', None), 'id', None)
        await ctx.send(view=WeatherView(owner_id, text, forecasts, icon=icon),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='urban', aliases=['urbandictionary'], extras={'usage': 'urban <word>'})
    async def urban(self, ctx, *, word: str):
        """Look up a term on Urban Dictionary."""
        data = await self.get_object('https://api.urbandictionary.com/v0/define', {'term': word[:200]})
        entries = data.get('list') if isinstance(data.get('list'), list) else []
        if not entries or not isinstance(entries[0], dict):
            return await ctx.send(view=error('No definition found.'))
        entry = entries[0]
        definition = str(entry.get('definition') or '')[:1024]
        example = str(entry.get('example') or '')[:512]
        await self.text(ctx, discord.utils.escape_markdown(str(entry.get('word') or word)[:150]),
                        definition + (f'\n\nExample: {example}' if example else ''))

    @commands.command(name='minecraft', extras={'usage': 'minecraft <username>'})
    async def minecraft(self, ctx, username: str):
        """Look up a Minecraft account."""
        if not re.fullmatch(r'[A-Za-z0-9_]{1,16}', username):
            return await ctx.send(view=error('Enter a valid Minecraft username.'))
        data = await self.get_object(f'https://api.mojang.com/users/profiles/minecraft/{quote(username, safe="")}')
        player_id = data.get('id')
        if not isinstance(player_id, str) or not re.fullmatch(r'[0-9a-fA-F]{32}', player_id):
            return await ctx.send(view=error('Minecraft account not found.'))
        name = discord.utils.escape_markdown(str(data.get('name') or username)[:16])
        await self.image(ctx, name, f'https://mc-heads.net/avatar/{player_id}/128', f'UUID: `{player_id}`')

    async def roblox_user(self, username):
        if not re.fullmatch(r'[A-Za-z0-9_]{1,20}', username):
            return None
        data = await self.post_json('https://users.roblox.com/v1/usernames/users',
                                    {'usernames': [username], 'excludeBannedUsers': False})
        entries = data.get('data') if isinstance(data, dict) else None
        user = entries[0] if isinstance(entries, list) and entries and isinstance(entries[0], dict) else None
        return user if user and isinstance(user.get('id'), int) and user['id'] > 0 else None

    @commands.command(name='roblox', extras={'usage': 'roblox <username>'})
    async def roblox(self, ctx, username: str):
        """Look up a Roblox account."""
        user = await self.roblox_user(username)
        if not user:
            return await ctx.send(view=error('Roblox account not found.'))
        name = discord.utils.escape_markdown(str(user.get('name') or username)[:40])
        await self.text(ctx, name, f'ID: `{user["id"]}`\nhttps://www.roblox.com/users/{user["id"]}/profile')

    @commands.command(name='rolimons', extras={'usage': 'rolimons <username>'})
    async def rolimons(self, ctx, username: str):
        """Find a Roblox player's Rolimons page."""
        user = await self.roblox_user(username)
        if not user:
            return await ctx.send(view=error('Roblox account not found.'))
        await self.text(ctx, 'Rolimons', f'https://www.rolimons.com/player/{user["id"]}')

    @commands.command(name='qr', extras={'usage': 'qr <text>'})
    async def qr(self, ctx, *, text: str):
        """Generate a QR code locally."""
        def generate():
            code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=4, border=4)
            code.add_data(text)
            code.make(fit=True)
            output = io.BytesIO()
            code.make_image(fill_color='black', back_color='white').save(output, format='PNG')
            output.seek(0)
            return output
        try:
            result = await asyncio.to_thread(generate)
        except (ValueError, qrcode.exceptions.DataOverflowError):
            return await ctx.send(view=error('Text is too long for a QR code.'))
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.TextDisplay('### QR Code'), ui.MediaGallery(discord.MediaGalleryItem(media='attachment://qr.png')), accent_colour=ACCENT))
        await ctx.send(view=view, file=discord.File(result, filename='qr.png'), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(ExternalTools())
