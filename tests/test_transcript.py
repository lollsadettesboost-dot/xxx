import datetime
import unittest
from types import SimpleNamespace as NS

from utils import transcript


class TranscriptTests(unittest.IsolatedAsyncioTestCase):
    def channel(self, message, limit=100_000):
        async def history(**_kwargs):
            yield message
        return NS(guild=NS(filesize_limit=limit), history=history)

    def message(self):
        nested = NS(content='<private>', children=[], accessory=None)
        middle = NS(content=None, children=[nested], accessory=None)
        root = NS(content=None, children=[middle], accessory=None)
        embed = NS(title='Title', description='Description', fields=[NS(name='Field', value='Value')],
                   footer=NS(text='Footer'))
        return NS(content='hello', embeds=[embed], components=[root], attachments=[], stickers=[],
                  edited_at=None, reference=None, created_at=datetime.datetime(2026, 1, 1),
                  author=NS(bot=False, display_avatar=NS(url='https://example.com/avatar'), display_name='Member'))

    async def test_nested_content_and_embed_fields_are_escaped(self):
        file = await transcript.build(self.channel(self.message()), 'Title', 'Info')
        try:
            body = file.read().decode()
        finally:
            file.close()
        self.assertIn('&lt;private&gt;', body)
        self.assertIn('Field', body)
        self.assertIn('Footer', body)

    async def test_oversized_transcript_fails_instead_of_truncating(self):
        with self.assertRaisesRegex(ValueError, 'upload limit'):
            await transcript.build(self.channel(self.message(), limit=50), 'Title', 'Info')

    async def test_unstored_attachments_are_labelled(self):
        message = self.message()
        message.attachments = [NS(url='https://cdn.discordapp.com/photo.png', filename='photo.png')]
        with await transcript.build(self.channel(message), 'Title', 'Info') as file:
            body = file.read().decode()
        self.assertIn('photo.png', body)
        self.assertIn('not stored in this transcript', body)
        self.assertIn('Discord link may expire', body)
