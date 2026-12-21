import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.externaltools import ExternalTools


class ExternalToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cog = ExternalTools()
        self.ctx = SimpleNamespace(send=AsyncMock(), guild=SimpleNamespace(), channel=SimpleNamespace(is_nsfw=lambda: False))

    async def test_ocr_uploads_public_image_and_returns_extracted_text(self):
        import io
        from PIL import Image
        image = io.BytesIO()
        Image.new('RGB', (4, 4), 'white').save(image, format='PNG')
        self.ctx.message = SimpleNamespace(attachments=[], reference=None)
        response = SimpleNamespace(status=200)
        class Request:
            async def __aenter__(self):
                return response
            async def __aexit__(self, *args):
                pass
        post = unittest.mock.Mock(return_value=Request())
        self.cog.session = SimpleNamespace(post=post)
        self.cog.read_response = AsyncMock(return_value={'ParsedResults': [{'ParsedText': 'Extracted'}]})
        with patch('cogs.externaltools.fetch_public', AsyncMock(return_value=image.getvalue())), \
             patch.dict('os.environ', {'OCR_SPACE_KEY': 'synthetic'}):
            await ExternalTools.ocr.callback(self.cog, self.ctx, 'https://example.com/image.png')
        self.assertEqual(post.call_args.kwargs['headers']['apikey'], 'synthetic')
        self.assertNotIn('synthetic', post.call_args.args[0])
        self.assertIn('Extracted', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_ocr_rejects_invalid_image_without_calling_provider(self):
        self.ctx.message = SimpleNamespace(attachments=[], reference=None)
        self.cog.session = SimpleNamespace(post=unittest.mock.Mock())
        with patch('cogs.externaltools.fetch_public', AsyncMock(return_value=b'not an image')):
            await ExternalTools.ocr.callback(self.cog, self.ctx, 'https://example.com/image.png')
        self.cog.session.post.assert_not_called()
        self.ctx.send.assert_awaited_once()

    async def test_religious_passage_lookups_quote_references(self):
        self.cog.get_json = AsyncMock(return_value={'reference': 'John 3:16', 'text': 'Example'})
        await ExternalTools.bible.callback(self.cog, self.ctx, reference='John 3:16')
        self.assertIn('John%203%3A16', self.cog.get_json.await_args.args[0])
        self.assertIn('Example', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.cog.get_json.return_value = {'data': {'text': 'Verse', 'numberInSurah': 255, 'surah': {'englishName': 'Al-Baqarah'}}}
        await ExternalTools.quran.callback(self.cog, self.ctx, '2:255')
        self.assertIn('2%3A255', self.cog.get_json.await_args.args[0])
        self.assertIn('Verse', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_random_bible_verse_button_fetches_and_updates(self):
        self.ctx.author = SimpleNamespace(id=7)
        self.cog.get_object = AsyncMock(side_effect=[
            {'reference': 'John 1:1', 'text': 'First', 'verses': [{'book_name': 'John', 'chapter': 1}]},
            {'reference': 'John 1:2', 'text': 'Second'},
        ])
        await ExternalTools.bible.callback(self.cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertIn('biblegateway.com', str(view.to_components()))
        denied = SimpleNamespace(user=SimpleNamespace(id=8), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        interaction = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()),
                                      message=SimpleNamespace(edit=AsyncMock()))
        await view.another(interaction)
        self.assertIn('Second', str(interaction.message.edit.await_args.kwargs['view'].to_components()))

    async def test_fortnite_key_and_kick_live_result(self):
        self.cog.get_object = AsyncMock(return_value={'data': {'account': {'name': 'Player'}, 'stats': {'all': {'overall': {'wins': 7, 'kd': 2, 'matches': 8}}}}})
        with patch.dict('os.environ', {'FORTNITE_API_KEY': 'synthetic'}, clear=False):
            await ExternalTools.fortnite.callback(self.cog, self.ctx, username='Player')
        self.assertEqual(self.cog.get_object.await_args.kwargs['headers'], {'Authorization': 'synthetic'})
        self.assertIn('**Wins:** 7', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.cog.get_object.return_value = {'livestream': {'session_title': 'Testing'}}
        await ExternalTools.kicklive.callback(self.cog, self.ctx, 'channel')
        self.assertIn('Testing', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_riot_games_use_fixed_hosts_and_report_real_results(self):
        self.cog.get_json = AsyncMock(side_effect=[{'puuid': 'id/with/slash'}, {'summonerLevel': 123},
            [{'queueType': 'RANKED_SOLO_5x5', 'tier': 'GOLD', 'rank': 'II', 'leaguePoints': 20, 'wins': 8, 'losses': 4}]])
        with patch.dict('os.environ', {'RIOT_API_KEY': 'synthetic'}):
            await ExternalTools.league.callback(self.cog, self.ctx, query='Player Name#EUW euw1')
        self.assertIn('GOLD II', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertIn('Player%20Name/EUW', self.cog.get_json.await_args_list[0].args[0])
        self.assertIn('id%2Fwith%2Fslash', self.cog.get_json.await_args_list[1].args[0])
        self.assertEqual(self.cog.get_json.await_args_list[0].kwargs['headers'], {'X-Riot-Token': 'synthetic'})
        self.cog.get_json = AsyncMock(side_effect=[{'puuid': 'player'}, {'history': [{'matchId': 'match'}]},
                                                    {'players': [{'puuid': 'player', 'stats': {'kills': 9, 'deaths': 5, 'assists': 4}}]}])
        with patch.dict('os.environ', {'RIOT_API_KEY': 'synthetic'}):
            await ExternalTools.valorant.callback(self.cog, self.ctx, query='Player#EU eu')
        self.assertIn('9 kills', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertTrue(ExternalTools.valorant.aliases == ['val'])

    async def test_riot_requires_key_and_valid_id_before_network(self):
        self.cog.get_json = AsyncMock()
        with patch.dict('os.environ', {'RIOT_API_KEY': ''}):
            await ExternalTools.league.callback(self.cog, self.ctx, query='Name#TAG')
        with patch.dict('os.environ', {'RIOT_API_KEY': 'synthetic'}):
            await ExternalTools.valorant.callback(self.cog, self.ctx, query='Name')
        self.cog.get_json.assert_not_awaited()

    async def test_json_shapes_and_mentions(self):
        self.cog.get_json = AsyncMock(return_value={'setup': 'Hello?', 'punchline': '@everyone'})
        await ExternalTools.joke.callback(self.cog, self.ctx)
        self.assertIn('Hello?', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(self.ctx.send.await_args.kwargs['allowed_mentions'].everyone)
        self.cog.get_json.return_value = ['unexpected']
        await ExternalTools.fact.callback(self.cog, self.ctx)
        self.assertIn('did not return', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_meme_filters_nsfw_results_in_public_channel(self):
        self.cog.get_json = AsyncMock(side_effect=[{'nsfw': True, 'url': 'https://example.com/1'},
                                                  {'nsfw': False, 'title': 'Safe', 'url': 'https://example.com/2'}])
        await ExternalTools.meme.callback(self.cog, self.ctx)
        self.assertEqual(self.cog.get_json.await_count, 2)
        self.assertIn('https://example.com/2', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.ctx.send.assert_awaited_once()

    async def test_translate_input_and_crypto_lookup(self):
        self.cog.get_json = AsyncMock(return_value={'bitcoin': {'usd': 123.45, 'usd_24h_change': 2.5}})
        await ExternalTools.translate.callback(self.cog, self.ctx, 'bad/code', text='hello')
        self.cog.get_json.assert_not_awaited()
        await ExternalTools.crypto.callback(self.cog, self.ctx, 'btc')
        self.assertIn('$123.45', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.assertEqual(self.cog.get_json.await_args.args[1]['ids'], 'bitcoin')

    async def test_fallbacks_for_jokes_and_attributed_panda_images(self):
        self.cog.get_json = AsyncMock(side_effect=[None, {'type': 'twopart', 'setup': 'Why?', 'delivery': 'Because.'}])
        await ExternalTools.joke.callback(self.cog, self.ctx)
        self.assertIn('Because.', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        info = {'url': 'https://upload.wikimedia.org/panda.jpg', 'descriptionurl': 'https://commons.wikimedia.org/wiki/File:Panda',
                'extmetadata': {'Artist': {'value': '<b>Example Author</b>'}, 'LicenseShortName': {'value': 'CC BY 4.0'},
                                'LicenseUrl': {'value': 'https://creativecommons.org/licenses/by/4.0/'}}}
        self.cog.get_json = AsyncMock(side_effect=[None, {'query': {'pages': {'1': {'imageinfo': [info]}}}}])
        await ExternalTools.panda.callback(self.cog, self.ctx)
        result = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('Example Author', result)
        self.assertIn('CC BY 4.0', result)
        self.assertIn('https://commons.wikimedia.org/wiki/File:Panda', result)

    async def test_duck_upgrades_provider_image_url_to_https(self):
        self.cog.get_json = AsyncMock(return_value={'url': 'http://random-d.uk/api/1.jpg'})
        await ExternalTools.duck.callback(self.cog, self.ctx)
        self.assertIn('https://random-d.uk/api/1.jpg', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_weather_and_account_lookup(self):
        self.cog.get_json = AsyncMock(return_value={'current_condition': [{'weatherDesc': [{'value': 'Clear'}], 'temp_C': '12', 'temp_F': '54', 'humidity': '50', 'windspeedKmph': '4'}],
                                                    'nearest_area': [{'areaName': [{'value': 'London'}], 'country': [{'value': 'UK'}]}]})
        await ExternalTools.weather.callback(self.cog, self.ctx, city='London')
        self.assertIn('12°C', str(self.ctx.send.await_args.kwargs['view'].to_components()))
        self.cog.get_json.return_value['current_condition'][0]['temp_C'] = 0
        self.cog.get_json.return_value['current_condition'][0]['FeelsLikeC'] = 0
        await ExternalTools.weather.callback(self.cog, self.ctx, city='London')
        text = str(self.ctx.send.await_args.kwargs['view'].to_components())
        self.assertIn('0°C', text)
        self.assertIn('Feels like `0°C`', text)
        self.cog.post_json = AsyncMock(return_value={'data': [{'id': 123, 'name': 'Builder'}]})
        await ExternalTools.roblox.callback(self.cog, self.ctx, 'Builder')
        self.assertIn('roblox.com/users/123/profile', str(self.ctx.send.await_args.kwargs['view'].to_components()))

    async def test_weather_forecast_uses_provider_data_and_owned_toggle(self):
        import discord
        self.ctx.author = SimpleNamespace(id=7)
        current = {'weatherDesc': [{'value': 'Clear'}], 'weatherIconUrl': [{'value': 'https://cdn.worldweatheronline.com/icon.png'}],
                   'temp_C': '7', 'temp_F': '45', 'FeelsLikeC': '5', 'humidity': '88', 'windspeedKmph': '4', 'visibility': '10'}
        area = {'areaName': [{'value': 'Milan'}], 'region': [{'value': 'Lombardia'}], 'country': [{'value': 'Italy'}]}
        days = [{'date': '2026-12-21', 'mintempC': '4', 'maxtempC': '9', 'hourly': [{'chanceofrain': '83'}],
                 'astronomy': [{'sunrise': '08:00 AM', 'sunset': '04:42 PM'}]},
                {'date': '2026-12-22', 'mintempC': '2', 'maxtempC': '7',
                 'hourly': [{'time': '1200', 'weatherDesc': [{'value': 'Haze'}]}]}]
        self.cog.get_json = AsyncMock(return_value={'current_condition': [current], 'nearest_area': [area], 'weather': days})
        await ExternalTools.weather.callback(self.cog, self.ctx, city='Milan')
        view = self.ctx.send.await_args.kwargs['view']
        text = str(view.to_components())
        self.assertIn('83%` hourly rain chance', text)
        self.assertIn('cdn.worldweatheronline.com/icon.png', text)
        self.assertIn('**Next days**', text)
        denied = SimpleNamespace(user=SimpleNamespace(id=8), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(denied))
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        button = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button))
        await button.callback(interaction)
        result = str(interaction.response.edit_message.await_args.kwargs['view'].to_components())
        self.assertIn('**Tuesday**', result)
        self.assertIn('Haze', result)

    async def test_qr_is_generated_locally(self):
        import io
        from PIL import Image
        await ExternalTools.qr.callback(self.cog, self.ctx, text='example')
        attachment = self.ctx.send.await_args.kwargs['file']
        image = Image.open(io.BytesIO(attachment.fp.read()))
        self.assertEqual(image.format, 'PNG')
        attachment.close()
