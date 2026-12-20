import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from cogs.moderation import Moderation


class ReactionSnipeTests(unittest.IsolatedAsyncioTestCase):
    async def test_reactions_are_scoped_and_bot_events_ignored(self):
        member = SimpleNamespace(bot=False)
        guild = SimpleNamespace(get_member=Mock(return_value=member))
        cog = Moderation(SimpleNamespace(user=SimpleNamespace(id=999), get_guild=Mock(return_value=guild)))
        payload = SimpleNamespace(guild_id=1, channel_id=2, user_id=3, message_id=4, emoji='⭐')
        await cog.on_raw_reaction_remove(payload)
        ctx = SimpleNamespace(channel=SimpleNamespace(id=2), send=AsyncMock())
        await Moderation.reactionsnipe.callback(cog, ctx)
        self.assertIn('⭐', str(ctx.send.await_args.kwargs['view'].to_components()))
        self.assertFalse(ctx.send.await_args.kwargs['allowed_mentions'].users)
        ctx.channel.id = 5
        await Moderation.reactionsnipe.callback(cog, ctx)
        self.assertIn('no removed reactions', str(ctx.send.await_args.kwargs['view'].to_components()).lower())
        member.bot = True
        payload.channel_id = 6
        await cog.on_raw_reaction_remove(payload)
        self.assertNotIn(6, cog.reactionsnipes)
        self.assertTrue(Moderation.reactionsnipe.checks)
