import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.videocount import VideoCount, video_keys


class VideoCountTests(unittest.IsolatedAsyncioTestCase):
    def test_video_types_and_duplicates(self):
        message = SimpleNamespace(id=1, attachments=[SimpleNamespace(filename='clip.MP4'), SimpleNamespace(filename='photo.png')],
                                  embeds=[SimpleNamespace(video=SimpleNamespace(url='https://example.com/a.mp4?q=1'))],
                                  content='https://example.com/a.mp4?q=2 https://example.com/a.mp4?q=3 https://example.com/no.txt')
        self.assertEqual(len(video_keys(message)), 3)

    async def test_hidden_channels_are_never_scanned(self):
        author, bot = object(), object()
        def perms(member):
            return SimpleNamespace(view_channel=member is bot, read_message_history=True)
        private = SimpleNamespace(permissions_for=perms, history=AsyncMock())
        ctx = SimpleNamespace(guild=SimpleNamespace(text_channels=[private], me=bot), author=author, send=AsyncMock())
        await VideoCount.videocount.callback(VideoCount(), ctx)
        private.history.assert_not_called()
        ctx.send.assert_awaited_once()
