import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.serverextras import ServerExtras


class ServerExtrasTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cog = ServerExtras(SimpleNamespace())
        self.ctx = SimpleNamespace(guild=SimpleNamespace(id=1), author=SimpleNamespace(id=55), send=AsyncMock())

    def content(self):
        return str(self.ctx.send.await_args.kwargs['view'].to_components())

    async def test_counts_and_hidden_channels(self):
        visible = SimpleNamespace(mention='<#1>', permissions_for=lambda member: SimpleNamespace(view_channel=True))
        hidden = SimpleNamespace(mention='<#2>', permissions_for=lambda member: SimpleNamespace(view_channel=False))
        self.ctx.guild.text_channels = [visible, hidden]
        self.ctx.guild.voice_channels = []
        self.ctx.guild.categories = []
        await ServerExtras.textchannels.callback(self.cog, self.ctx)
        self.assertIn('<#1>', self.content())
        self.assertNotIn('<#2>', self.content())
        await ServerExtras.channelcount.callback(self.cog, self.ctx)
        self.assertIn('Text: 2', self.content())
        self.assertFalse(self.ctx.send.await_args.kwargs['allowed_mentions'].everyone)

    async def test_private_thread_not_visible_without_membership(self):
        permissions = SimpleNamespace(view_channel=True, manage_threads=False)
        hidden = SimpleNamespace(mention='<#1>', permissions_for=lambda member: permissions,
                                 is_private=lambda: True, owner_id=99, members=[])
        visible = SimpleNamespace(mention='<#2>', permissions_for=lambda member: permissions,
                                  is_private=lambda: True, owner_id=99, members=[SimpleNamespace(id=55)])
        self.ctx.guild.active_threads = AsyncMock(return_value=[hidden, visible])
        await ServerExtras.threadlist.callback(self.cog, self.ctx)
        self.assertNotIn('<#1>', self.content())
        self.assertIn('<#2>', self.content())

    async def test_role_counts_and_webhook_permission(self):
        role_small = SimpleNamespace(name='Small', members=[1], is_default=lambda: False)
        role_large = SimpleNamespace(name='Large', members=[1, 2, 3], is_default=lambda: False)
        self.ctx.guild.chunked = True
        self.ctx.guild.roles = [role_small, role_large]
        await ServerExtras.biggestrole.callback(self.cog, self.ctx)
        self.assertIn('Large', self.content())
        await ServerExtras.smallestrole.callback(self.cog, self.ctx)
        self.assertIn('Small', self.content())
        self.assertEqual(len(ServerExtras.webhooklist.checks), 2)

    async def test_splash_missing_and_thread_api_failure(self):
        self.ctx.guild.splash = None
        await ServerExtras.splash.callback(self.cog, self.ctx)
        self.assertIn('no image', self.content())
        response = SimpleNamespace(status=403, reason='Forbidden')
        self.ctx.guild.active_threads = AsyncMock(side_effect=discord.Forbidden(response, 'denied'))
        await ServerExtras.threadcount.callback(self.cog, self.ctx)
        self.assertIn("Couldn't fetch active threads", self.content())

    async def test_roles_and_emojis_page_without_truncation_or_mentions(self):
        guild = self.ctx.guild
        guild.name = 'Test'
        guild.roles = [SimpleNamespace(id=n, mention=f'<@&{n}>', position=n, is_default=lambda: False)
                       for n in range(1, 13)]
        await ServerExtras.rolelist.callback(self.cog, self.ctx)
        view = self.ctx.send.await_args.kwargs['view']
        self.assertEqual(view.pages, 2)
        self.assertIn('<@&12>', self.content())
        self.assertFalse(self.ctx.send.await_args.kwargs['allowed_mentions'].roles)
        guild.emoji_limit = 50
        guild.emojis = [SimpleNamespace(id=100, name='test', url='https://cdn.discordapp.com/emojis/100.png')]
        await ServerExtras.emojilist.callback(self.cog, self.ctx)
        self.assertIn('1 of 50 emojis', self.content())
        self.assertIn('`100`', self.content())
        self.assertFalse(any(isinstance(x, discord.ui.Button) for x in self.ctx.send.await_args.kwargs['view'].walk_children()))
