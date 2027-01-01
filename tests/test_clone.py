import asyncio
import json
from contextlib import asynccontextmanager
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from cogs.clone import Clone, ClonePanel, media_filename, media_naming, media_urls
from utils import db


class Role:
    type = discord.Role
    def __init__(self, ident, name, permissions=0, managed=False):
        self.id, self.name, self.position, self.managed = ident, name, ident, managed
        self.permissions = discord.Permissions(permissions)
        self.colour = discord.Colour.default()
        self.hoist = self.mentionable = False


class Channel:
    def __init__(self, ident, name, kind, category_id=None, overwrites=None):
        self.id, self.name, self.type, self.category_id, self.position = ident, name, kind, category_id, ident
        self.overwrites = overwrites or {}
        self.topic, self.nsfw, self.slowmode_delay = None, False, 0


def guild(ident, roles, channels):
    return SimpleNamespace(id=ident, default_role=roles[0], fetch_roles=AsyncMock(return_value=roles),
        fetch_channels=AsyncMock(return_value=channels), get_member=lambda _: None, bitrate_limit=96000,
        create_role=AsyncMock(), create_category=AsyncMock(), create_text_channel=AsyncMock(), create_voice_channel=AsyncMock())


@asynccontextmanager
async def temporary_db():
    previous = os.getcwd()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        await db.init()
        try:
            yield
        finally:
            await db.conn.close()
            db.conn = None
            db.DB_PATH = db.DEFAULT_DB_PATH
            db.release_use_lock()
            os.chdir(previous)


class CloneTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_routes_all_actions_to_existing_commands(self):
        async with temporary_db():
            bot = SimpleNamespace(is_owner=AsyncMock(return_value=True))
            cog = Clone(bot)
            await cog.cog_load()
            author = SimpleNamespace(id=5)
            ctx = SimpleNamespace(author=author, guild=SimpleNamespace(id=1, name='Server', icon=None))
            session = ClonePanel(ctx, cog)
            run_patch = patch.object(ClonePanel, "run", new_callable=AsyncMock)
            run = run_patch.start()
            self.addCleanup(run_patch.stop)
            scenarios = {
                'server': ['1', '2'], 'category': ['1', '2', '3', ''],
                'media': ['1', '2', 'name prefix 2 1 keep'], 'paid': ['1', '2', '3', '4', ''],
                'stop': ['1'], 'hide': ['1', '20'], 'unhide': ['1'], 'webhooks': ['1', '2'],
            }
            for action, values in scenarios.items():
                with self.subTest(action=action):
                    view = await session.view()
                    choose = next(item for item in view.walk_children() if isinstance(item, discord.ui.Select))
                    choose._values = [action]
                    response = SimpleNamespace(send_modal=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock())
                    interaction = SimpleNamespace(user=author, guild_id=1, response=response)
                    await choose.callback(interaction)
                    view = response.edit_message.await_args.kwargs['view']
                    edit = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Edit settings')
                    await edit.callback(interaction)
                    modal = response.send_modal.await_args.args[0]
                    await modal._cb(interaction, values)
                    view = response.edit_message.await_args.kwargs['view']
                    review = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Launch')
                    self.assertFalse(review.disabled)
                    await review.callback(interaction)
                    expected = {'stop': 'stop_media', 'hide': 'hide', 'unhide': 'unhide',
                                'category': 'category_setup'}.get(action, 'clone_' + action)
                    self.assertEqual(run.await_args.args[1].__name__, expected)
            self.assertEqual(run.await_count, len(scenarios))

    async def test_cancelling_an_ephemeral_confirmation_keeps_it_private(self):
        from utils.components import send_confirm
        author = SimpleNamespace(id=5)
        message = SimpleNamespace(flags=discord.MessageFlags(ephemeral=True), delete=AsyncMock())
        ctx = SimpleNamespace(author=author, guild=None, send=AsyncMock(return_value=message))
        channel = SimpleNamespace(send=AsyncMock())
        interaction = SimpleNamespace(user=author, message=message, channel=channel,
            response=SimpleNamespace(edit_message=AsyncMock(), defer=AsyncMock()))
        await send_confirm(ctx, 'Copy messages?', 'Copy', AsyncMock(), 'Clone cancelled.')
        view = ctx.send.await_args.kwargs['view']
        await next(item for item in view.children if item.label == 'Cancel').callback(interaction)
        self.assertIn('Clone cancelled.', interaction.response.edit_message.await_args.kwargs['embed'].description)
        channel.send.assert_not_awaited()

    async def test_reopening_panel_prefills_saved_inputs_and_does_not_launch(self):
        async with temporary_db():
            cog = Clone(SimpleNamespace(is_owner=AsyncMock(return_value=True)))
            await cog.cog_load()
            await cog.save_clone_settings(5, 'webhooks', {'source': '123', 'target': '456', 'emoji_base': 'copy'})
            ctx = SimpleNamespace(author=SimpleNamespace(id=5), guild=SimpleNamespace(id=1, name='Server'))
            panel = ClonePanel(ctx, cog, action='webhooks')
            panel.run = AsyncMock()
            view = await panel.view()
            edit = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Edit settings')
            i = SimpleNamespace(user=ctx.author, guild_id=1, response=SimpleNamespace(send_modal=AsyncMock()))
            await edit.callback(i)
            modal = i.response.send_modal.await_args.args[0]
            self.assertEqual([item.default for item in modal.inputs], ['123', '456', 'copy'])
            panel.run.assert_not_awaited()

    async def test_clones_emoji_bytes_and_reuses_persisted_ids(self):
        async with temporary_db():
            flags = discord.Permissions(manage_expressions=True)
            actor = SimpleNamespace(id=5, guild_permissions=flags)
            source_emojis = [SimpleNamespace(id=11, name='old', animated=False, managed=False, roles=[]),
                             SimpleNamespace(id=12, name='moving', animated=True, managed=False, roles=[])]
            new_emoji = SimpleNamespace(id=101, name='moved01', animated=False, managed=False)
            new_gif = SimpleNamespace(id=102, name='moved02', animated=True, managed=False)
            source = SimpleNamespace(id=1, me=actor, fetch_member=AsyncMock(return_value=actor),
                                     fetch_emojis=AsyncMock(return_value=source_emojis))
            target = SimpleNamespace(id=2, me=actor, emoji_limit=50, fetch_member=AsyncMock(return_value=actor),
                                     fetch_emojis=AsyncMock(side_effect=[[], [new_emoji, new_gif]]),
                                     create_custom_emoji=AsyncMock(side_effect=[new_emoji, new_gif]))
            cog = Clone(None)
            await cog.cog_load()
            with patch('utils.clone_emojis.fetch_public', AsyncMock(side_effect=[b'\x89PNG\r\n\x1a\n', b'GIF89a'])) as fetch:
                result = await cog.copy_emojis(source, target, 'moved', 5, asyncio.Event())
                again = await Clone(None).copy_emojis(source, target, 'another', 5, asyncio.Event())
                self.assertEqual(fetch.await_count, 2)
                self.assertTrue(fetch.await_args_list[1].args[0].endswith('/12.gif'))
            self.assertEqual([c.kwargs['name'] for c in target.create_custom_emoji.await_args_list], ['moved01', 'moved02'])
            self.assertEqual((result.created, again.created, again.reused), (2, 0, 2))
            self.assertEqual(again.mapping, {11: new_emoji, 12: new_gif})

    async def test_emoji_id_remapping_reaches_embed_and_components_without_mutating_source(self):
        from utils.webhook_snapshot import WebhookSnapshot
        original = '<:old:11> <a:wave:12> <:outside:999>'
        target = {11: SimpleNamespace(id=101, name='moved01', animated=False),
                  12: SimpleNamespace(id=102, name='moved02', animated=True)}
        message = SimpleNamespace(
            attachments=[], author=None, flags=discord.MessageFlags(components_v2=False),
            content=original, embeds=[discord.Embed(title=original, description=original)
                                      .set_thumbnail(url='https://cdn.discordapp.com/emojis/11.png?size=128')],
            components=[SimpleNamespace(to_dict=lambda: {'type': 1, 'components': [
                {'type': 2, 'style': 5, 'label': 'Docs', 'url': 'https://example.org', 'emoji': {'id': '12', 'name': 'wave'}},
            ]})],
        )
        snap = await WebhookSnapshot.build(message, limit=100, timeout=15, emoji_map=target)
        expected = '<:moved01:101> <a:moved02:102> <:outside:999>'
        self.assertEqual(snap.options['content'], expected)
        self.assertEqual(snap.options['embeds'][0].title, expected)
        self.assertEqual(snap.options['embeds'][0].thumbnail.url, 'https://cdn.discordapp.com/emojis/101.png?size=128')
        self.assertEqual(snap.options['view'].to_components()[0]['components'][0]['emoji'],
                         {'id': '102', 'name': 'moved02', 'animated': True})
        self.assertEqual(message.content, original)

    async def test_emoji_clone_does_not_drop_role_restrictions_or_overwrite_names(self):
        async with temporary_db():
            actor = SimpleNamespace(id=5, guild_permissions=discord.Permissions(manage_expressions=True))
            protected = SimpleNamespace(id=11, name='staff', animated=False, managed=False, _roles=[88], roles=[])
            standard = SimpleNamespace(id=12, name='public', animated=False, managed=False, roles=[])
            source = SimpleNamespace(id=1, me=actor, fetch_member=AsyncMock(return_value=actor),
                                     fetch_emojis=AsyncMock(return_value=[protected, standard]),
                                     fetch_roles=AsyncMock(return_value=[Role(88, 'Staff')]))
            target = SimpleNamespace(id=2, me=actor, emoji_limit=50, fetch_member=AsyncMock(return_value=actor),
                                     fetch_emojis=AsyncMock(return_value=[SimpleNamespace(
                                         id=99, name='moved01', animated=False, managed=False)]),
                                     fetch_roles=AsyncMock(return_value=[]), create_custom_emoji=AsyncMock(
                                         return_value=SimpleNamespace(id=102, name='moved02', animated=False)))
            cog = Clone(None)
            await cog.cog_load()
            with patch('utils.clone_emojis.fetch_public', AsyncMock(return_value=b'\x89PNG\r\n\x1a\n')):
                result = await cog.copy_emojis(source, target, 'moved', 5, asyncio.Event())
            self.assertEqual((result.created, result.skipped), (1, 1))
            self.assertEqual(set(result.mapping), {12})
            self.assertEqual(target.create_custom_emoji.await_args.kwargs['name'], 'moved02')

    async def test_webhook_replay_later_uses_saved_cross_server_emoji_map(self):
        async with temporary_db():
            hook = SimpleNamespace(id=500, send=AsyncMock(return_value=SimpleNamespace(id=991)))
            new_emoji = SimpleNamespace(id=1001, name='moved01', animated=True)
            source_guild = SimpleNamespace(id=30)
            target_guild = SimpleNamespace(id=40, fetch_emojis=AsyncMock(return_value=[new_emoji]))
            async def history(**kwargs):
                yield SimpleNamespace(id=7, webhook_id=100, content='<a:old:123>', embeds=[], attachments=[],
                                      components=[], flags=discord.MessageFlags(), author=None)
            source = SimpleNamespace(id=5, guild=source_guild, history=history, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=[{'id': '100', 'type': 1, 'name': 'Updates'}]))))
            target = SimpleNamespace(id=6, guild=target_guild, webhooks=AsyncMock(return_value=[hook]))
            cog = Clone(None)
            await cog.cog_load()
            await db.execute('INSERT INTO clone_emoji_map VALUES (?,?,?,?)', 30, 40, 123, 1001)
            await db.execute('INSERT INTO clone_webhook_map VALUES (?,?,?)', 100, 6, 500)
            result = await Clone(None).copy_webhooks(source, target, history=True)
            self.assertEqual(result.messages, 1)
            self.assertEqual(hook.send.await_args.kwargs['content'], '<a:moved01:1001>')

    async def test_server_panel_passes_emoji_base_to_confirmation(self):
        async with temporary_db():
            actor = SimpleNamespace(id=5)
            ctx = SimpleNamespace(author=actor, guild=SimpleNamespace(id=1))
            cog = Clone(SimpleNamespace(is_owner=AsyncMock(return_value=True)))
            await cog.cog_load()
            await cog.save_clone_settings(5, 'server', {'source': '1', 'target': '2',
                                                       'options': 'webhooks emojis', 'emoji_base': 'Renamed'})
            workspace = ClonePanel(ctx, cog)
            workspace.run = AsyncMock()
            view = await workspace.view()
            self.assertIn('Renamed01', str(view.to_components()))
            launch = next(item for item in view.walk_children() if getattr(item, 'label', None) == 'Launch')
            await launch.callback(SimpleNamespace(user=actor, guild_id=1))
            self.assertEqual(workspace.run.await_args.kwargs['options'], 'webhooks emojis=Renamed')
            cog.confirm_clone = AsyncMock()
            await cog.clone_server.callback(cog, ctx, 1, 2, options='webhooks emojis=Renamed')
            cog.confirm_clone.assert_awaited_once_with(ctx, 1, 2, None, {'webhooks'}, emoji_prefix='Renamed')

    async def test_direct_cross_server_webhook_copy_transfers_and_remaps_emojis_before_replay(self):
        async with temporary_db():
            actor = SimpleNamespace(id=5, guild_permissions=discord.Permissions(manage_expressions=True))
            source_guild = SimpleNamespace(id=30, me=actor, fetch_member=AsyncMock(return_value=actor),
                fetch_emojis=AsyncMock(return_value=[SimpleNamespace(id=123, animated=False, managed=False, roles=[])]))
            copied = SimpleNamespace(id=1001, name='new01', animated=False, managed=False)
            target_guild = SimpleNamespace(id=40, me=actor, fetch_member=AsyncMock(return_value=actor), emoji_limit=50,
                fetch_emojis=AsyncMock(return_value=[]), create_custom_emoji=AsyncMock(return_value=copied))
            hook = SimpleNamespace(id=500, send=AsyncMock(return_value=SimpleNamespace(id=991)))
            source, target = MagicMock(spec=discord.TextChannel), MagicMock(spec=discord.TextChannel)
            source.id, source.guild = 5, source_guild
            target.id, target.guild = 6, target_guild
            source._state = SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=[{'id': '100', 'type': 1, 'name': 'Updates'}])))
            target.webhooks = AsyncMock(return_value=[])
            target.create_webhook = AsyncMock(return_value=hook)
            async def history(**kwargs):
                yield SimpleNamespace(id=7, webhook_id=100, content='', attachments=[], components=[],
                                      embeds=[discord.Embed(description='<:old:123> <:no_copy:124>')],
                                      flags=discord.MessageFlags(), author=None)
            source.history = history
            cog = Clone(SimpleNamespace(get_channel={5: source, 6: target}.get, is_owner=AsyncMock(return_value=True)))
            await cog.cog_load()
            cog.webhook_access = AsyncMock(return_value=True)
            cog.progress_message = AsyncMock(return_value=object())
            cog.update_progress = AsyncMock()
            with patch('cogs.clone.send_confirm', new_callable=AsyncMock) as dialog, patch(
                'utils.clone_emojis.fetch_public', AsyncMock(return_value=b'\x89PNG\r\n\x1a\n')
            ):
                await cog.clone_webhooks.callback(cog, SimpleNamespace(author=actor, send=AsyncMock()), 5, 6,
                                                  options='emojis=new')
                target_guild.create_custom_emoji.assert_not_awaited()
                await dialog.await_args.args[3](SimpleNamespace(user=actor))
            self.assertEqual(target_guild.create_custom_emoji.await_args.kwargs['name'], 'new01')
            self.assertEqual(hook.send.await_args.kwargs['embeds'][0].description, '<:new01:1001> :no_copy:')

    async def test_strict_webhook_snapshot_never_keeps_unmapped_emoji_icons_or_cdn_urls(self):
        from utils.webhook_snapshot import WebhookSnapshot
        old_url = 'https://cdn.discordapp.com/emojis/123.png?size=128'
        new = SimpleNamespace(id=777, name='local', animated=False)
        message = SimpleNamespace(attachments=[], author=None, flags=discord.MessageFlags(),
            content=f'<:local:777> <:old:123> {old_url}', components=[],
            embeds=[discord.Embed(title='Update').set_thumbnail(url=old_url)])
        snapshot = await WebhookSnapshot.build(message, limit=100, timeout=15, target_emoji_ids={777})
        self.assertIn('<:local:777>', snapshot.options['content'])
        self.assertNotIn('123', snapshot.options['content'])
        self.assertNotIn('thumbnail', snapshot.options['embeds'][0].to_dict())
        self.assertTrue(snapshot.adjusted)

    async def test_webhook_history_replays_oldest_first_with_embeds_and_only_mapped_authors(self):
        async with temporary_db():
            hook = SimpleNamespace(id=500, send=AsyncMock(return_value=SimpleNamespace(id=991)))
            source_payload = [{'id': '100', 'type': 1, 'name': 'Updates'}]
            embed = discord.Embed(title='Release', description='Original layout', color=0x253B55)
            embed.add_field(name='Details', value='Shipped', inline=False)
            messages = [
                SimpleNamespace(id=91, webhook_id=None),
                SimpleNamespace(id=92, webhook_id=101),
                SimpleNamespace(id=93, webhook_id=100, content='Release @everyone', embeds=[embed],
                                components=[], attachments=[], author=None, flags=discord.MessageFlags()),
            ]
            async def history(**kwargs):
                self.assertEqual(kwargs, {'limit': None, 'oldest_first': True})
                for message in messages:
                    yield message
            source = SimpleNamespace(id=5, history=history, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=source_payload))))
            target = SimpleNamespace(id=6, webhooks=AsyncMock(side_effect=[[], [hook]]),
                                     create_webhook=AsyncMock(return_value=hook))
            cog = Clone(None)
            await cog.cog_load()
            first = await cog.copy_webhooks(source, target, history=True)
            again = await Clone(None).copy_webhooks(source, target, history=True)
            self.assertEqual((first.messages, again.messages, again.messages_present), (1, 0, 1))
            hook.send.assert_awaited_once()
            sent = hook.send.await_args.kwargs
            self.assertEqual(sent['embeds'][0].to_dict(), embed.to_dict())
            self.assertEqual(sent['content'], 'Release @everyone')
            self.assertFalse(sent.get('silent', False))
            self.assertFalse(sent['allowed_mentions'].everyone)

    async def test_webhook_layout_copies_v2_structure_without_forwarding_source_credentials(self):
        async with temporary_db():
            hook = SimpleNamespace(id=500, send=AsyncMock(return_value=SimpleNamespace(id=991)))
            secret = 'https://discord.com/api/webhooks/123/private-source-token'
            component = {'type': 17, 'accent_color': 0x253B55, 'components': [
                {'type': 10, 'content': 'Release\n' + secret},
                {'type': 14, 'divider': True, 'spacing': 1},
                {'type': 1, 'components': [
                    {'type': 2, 'style': 1, 'label': 'Open', 'custom_id': 'source:control'},
                    {'type': 2, 'style': 5, 'label': 'Docs', 'url': 'https://example.org/docs'},
                ]},
            ]}
            message = SimpleNamespace(id=81, webhook_id=100, content='', embeds=[], attachments=[], author=None,
                                      flags=discord.MessageFlags(components_v2=True),
                                      components=[SimpleNamespace(to_dict=lambda: component)])
            async def history(**kwargs):
                yield message
            source = SimpleNamespace(id=5, history=history, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=[{'id': '100', 'type': 1, 'name': 'Updates'}]))))
            target = SimpleNamespace(id=6, webhooks=AsyncMock(return_value=[]),
                                     create_webhook=AsyncMock(return_value=hook))
            cog = Clone(None)
            await cog.cog_load()
            result = await cog.copy_webhooks(source, target, history=True)
            self.assertEqual(result.messages, 1)
            kwargs = hook.send.await_args.kwargs
            view = kwargs['view']
            payload = view.to_components()
            self.assertTrue(view.has_components_v2())
            from discord.http import handle_message_parameters
            with handle_message_parameters(view=view, allowed_mentions=discord.AllowedMentions.none()) as params:
                self.assertTrue(discord.MessageFlags._from_value(params.payload['flags']).components_v2)
                self.assertEqual(params.payload['components'], payload)
            self.assertEqual(payload[0]['accent_color'], 0x253B55)
            self.assertEqual([item['type'] for item in payload[0]['components']], [10, 14, 1])
            self.assertIn('https://example.org/docs', str(payload))
            self.assertNotIn('source:control', str(payload))
            self.assertNotIn('private-source-token', str(payload))

    async def test_webhook_layout_rebinds_uploaded_files_and_embed_images(self):
        from utils.webhook_snapshot import WebhookSnapshot
        attachment_url = 'https://cdn.discordapp.com/attachments/1/2/image.png?sig=short-lived'
        attachment = SimpleNamespace(id=2, url=attachment_url, filename='image.png', size=3, description='diagram')
        v2 = SimpleNamespace(attachments=[attachment], author=None, flags=discord.MessageFlags(components_v2=True),
                             components=[SimpleNamespace(to_dict=lambda: {'type': 12, 'items': [
                                 {'media': {'url': attachment_url}, 'description': 'diagram', 'spoiler': True},
                             ]})])
        download = AsyncMock(return_value=b'png')
        snapshot = await WebhookSnapshot.build(v2, limit=100, timeout=42, download=download)
        try:
            download.assert_awaited_once_with(attachment_url, limit=100, timeout_seconds=42)
            self.assertEqual(snapshot.options['view'].to_components()[0]['items'][0]['media']['url'],
                             'attachment://image.png')
            self.assertEqual(snapshot.options['files'][0].description, 'diagram')
        finally:
            snapshot.close()
        embed = discord.Embed(description='Diagram').set_image(url=attachment_url)
        classic = SimpleNamespace(attachments=[attachment], author=None, flags=discord.MessageFlags(),
                                  components=[], content='', embeds=[embed])
        snapshot = await WebhookSnapshot.build(classic, limit=100, timeout=42, download=download)
        try:
            self.assertEqual(snapshot.options['embeds'][0].image.url, 'attachment://image.png')
        finally:
            snapshot.close()

    async def test_webhook_embed_uploads_cdn_images_without_message_attachments(self):
        from utils.webhook_snapshot import WebhookSnapshot
        image = 'https://cdn.discordapp.com/attachments/1/20/graphic.png?ex=original'
        thumbnail = 'https://cdn.discordapp.com/attachments/1/21/icon.gif?ex=original'
        proxy = 'https://media.discordapp.net/attachments/1/21/icon.gif?ex=refreshed'
        embed = discord.Embed.from_dict({
            'image': {'url': image},
            'thumbnail': {'url': thumbnail, 'proxy_url': proxy},
        })
        message = SimpleNamespace(attachments=[], author=None, flags=discord.MessageFlags(),
                                  components=[], content='', embeds=[embed, discord.Embed().set_image(url=proxy)])
        download = AsyncMock(side_effect=[b'png', ValueError('Expired URL'), b'GIF89a'])
        snapshot = await WebhookSnapshot.build(message, limit=100, timeout=42, download=download)
        try:
            result, duplicate = snapshot.options['embeds']
            self.assertEqual(result.image.url, 'attachment://graphic.png')
            self.assertEqual(result.thumbnail.url, 'attachment://icon.gif')
            self.assertEqual(duplicate.image.url, result.thumbnail.url)
            self.assertEqual([(f.filename, f.fp.read()) for f in snapshot.files],
                             [('graphic.png', b'png'), ('icon.gif', b'GIF89a')])
            self.assertEqual([call.args[0] for call in download.await_args_list], [image, thumbnail, proxy])
            self.assertEqual([call.kwargs['limit'] for call in download.await_args_list], [100, 97, 97])
            self.assertFalse(snapshot.adjusted)
            from discord.http import handle_message_parameters
            with handle_message_parameters(embeds=snapshot.options['embeds'], files=snapshot.files) as params:
                payload = json.loads(params.multipart[0]['value'])
                self.assertEqual(payload['embeds'][0]['thumbnail']['url'], 'attachment://icon.gif')
                self.assertEqual([file['filename'] for file in payload['attachments']], ['graphic.png', 'icon.gif'])
        finally:
            snapshot.close()

    async def test_webhook_layout_uploads_standalone_cdn_thumbnail_and_gallery(self):
        from utils.webhook_snapshot import WebhookSnapshot
        image = 'https://cdn.discordapp.com/attachments/1/20/graphic.png?ex=original'
        component = {'type': 17, 'components': [
            {'type': 9, 'components': [{'type': 10, 'content': 'Diagram'}],
             'accessory': {'type': 11, 'media': {'url': image}}},
            {'type': 12, 'items': [{'media': {'url': image}, 'description': 'Diagram'}]},
        ]}
        message = SimpleNamespace(attachments=[], author=None, flags=discord.MessageFlags(components_v2=True),
                                  components=[SimpleNamespace(to_dict=lambda: component)])
        download = AsyncMock(return_value=b'png')
        snapshot = await WebhookSnapshot.build(message, limit=100, timeout=42, download=download)
        try:
            section, gallery = snapshot.options['view'].to_components()[0]['components']
            self.assertEqual(section['accessory']['media']['url'], 'attachment://graphic.png')
            self.assertEqual(gallery['items'][0]['media']['url'], 'attachment://graphic.png')
            self.assertEqual(gallery['items'][0]['description'], 'Diagram')
            download.assert_awaited_once_with(image, limit=100, timeout_seconds=42)
        finally:
            snapshot.close()

    async def test_webhook_posting_does_not_continue_after_permission_revocation(self):
        hook = SimpleNamespace(send=AsyncMock())
        message = SimpleNamespace(id=7, webhook_id=100, content='Private', embeds=[], components=[], attachments=[],
                                  flags=discord.MessageFlags(), author=None)
        async def history(**_):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(id=6)
        cog = Clone(None)
        cog.webhook_access = AsyncMock(side_effect=[True, False])
        from cogs.clone import WebhookCopy
        result = WebhookCopy()
        async with temporary_db():
            await cog.cog_load()
            await cog.replay_webhook_messages(source, target, {100: hook}, result, user_id=9)
        self.assertEqual(result.messages_failed, 1)
        hook.send.assert_not_awaited()

    async def test_clone_panel_settings_are_saved_by_owner_across_new_cogs(self):
        async with temporary_db():
            cog = Clone(None)
            await cog.cog_load()
            settings = {'source': '123', 'target': '456', 'options': 'webhooks'}
            await cog.save_clone_settings(9, 'server', settings)
            fresh = Clone(None)
            self.assertEqual(await fresh.load_clone_settings(9, 'server'), settings)
            self.assertEqual(await fresh.load_clone_settings(10, 'server'), {})
            self.assertEqual(await fresh.load_clone_settings(9, 'category'), {})

    async def test_replays_excluded_and_deleted_webhook_messages_through_one_neutral_webhook(self):
        async with temporary_db():
            standard = SimpleNamespace(id=501, send=AsyncMock(return_value=SimpleNamespace(id=1001)))
            replay = SimpleNamespace(id=502, send=AsyncMock(side_effect=[SimpleNamespace(id=1002), SimpleNamespace(id=1003)]))
            author = SimpleNamespace(display_name='Original app', display_avatar=SimpleNamespace(url='https://example.com/a.png'))
            def message(mid, wid):
                return SimpleNamespace(id=mid, webhook_id=wid, content='Announcement', embeds=[discord.Embed(title='Update')],
                                       components=[], attachments=[], author=author, flags=discord.MessageFlags())
            async def history(**_):
                for item in (message(91, None), message(92, 101), message(93, 100), message(94, 102)):
                    yield item
            source = SimpleNamespace(id=5, history=history, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=[{'id': '100', 'type': 1, 'name': 'Updates'},
                                                       {'id': '101', 'type': 1, 'application_id': '789', 'name': 'App'}]))))
            target = SimpleNamespace(id=6, webhooks=AsyncMock(side_effect=[[], [standard, replay]]),
                                     create_webhook=AsyncMock(side_effect=[standard, replay]))
            cog = Clone(None)
            await cog.cog_load()
            first = await cog.copy_webhooks(source, target, history=True, include_unmapped=True)
            second = await Clone(None).copy_webhooks(source, target, history=True, include_unmapped=True)
            self.assertEqual((first.created, first.skipped, first.messages, first.messages_via_replay), (1, 1, 3, 2))
            self.assertEqual((second.messages, second.messages_present, second.messages_unmapped), (0, 3, 0))
            standard.send.assert_awaited_once()
            self.assertEqual(replay.send.await_count, 2)
            sent = replay.send.await_args.kwargs
            self.assertNotIn('username', sent)
            self.assertNotIn('avatar_url', sent)
            self.assertEqual(sent['embeds'][0].title, 'Update')
            self.assertFalse(sent['allowed_mentions'].everyone)
            self.assertEqual(target.create_webhook.await_count, 2)
            self.assertTrue(all(call.kwargs['name'] != 'App' for call in target.create_webhook.await_args_list))

    async def test_source_setup_panel_renders_saved_category_video_configuration(self):
        async with temporary_db():
            bot = SimpleNamespace(is_owner=AsyncMock(return_value=True))
            owner = SimpleNamespace(id=9)
            ctx = SimpleNamespace(author=owner, guild=SimpleNamespace(id=1, name='Server'))
            cog = Clone(bot)
            await cog.cog_load()
            await cog.save_clone_settings(9, 'category', {'source': '1', 'target': '2',
                                                        'category': 'Exclusive', 'naming': 'Liability prefix 2 1 keep'})
            view = await ClonePanel(ctx, cog, action='category').view()
            serialized = str(view.to_components())
            for label in ('Setup Panel', 'Category + Videos', 'Source', 'Target', 'Clone options',
                          'Video rename', 'Liability01.mp4', 'Liability02.mp4', 'Extra param', 'Exclusive'):
                self.assertIn(label, serialized)
            buttons = {item.label: item for item in view.walk_children() if isinstance(item, discord.ui.Button)}
            self.assertTrue({'Source', 'Target', 'Extra', 'Launch'} <= buttons.keys())
            self.assertFalse(buttons['Launch'].disabled)

    async def test_category_source_picker_saves_category_by_id(self):
        async with temporary_db():
            actor = SimpleNamespace(id=9, guild_permissions=discord.Permissions(manage_channels=True))
            cat = Channel(30, 'Exclusive', discord.ChannelType.category)
            server = guild(1, [Role(1, '@everyone')], [cat, Channel(31, 'Excluded', discord.ChannelType.text, 30)])
            server.name = 'Server'
            server.me = actor
            server.fetch_member = AsyncMock(return_value=actor)
            bot = SimpleNamespace(is_owner=AsyncMock(return_value=True), get_guild=lambda _: server)
            cog = Clone(bot)
            await cog.cog_load()
            ctx = SimpleNamespace(author=actor, guild=SimpleNamespace(id=1, name='Server'))
            workspace = ClonePanel(ctx, cog, action='category')
            panel = await workspace.view()
            source = next(item for item in panel.walk_children() if getattr(item, 'label', None) == 'Source')
            interaction = SimpleNamespace(user=actor, guild_id=1,
                response=SimpleNamespace(send_modal=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock(),
                                         defer=AsyncMock()), edit_original_response=AsyncMock())
            await source.callback(interaction)
            modal = interaction.response.send_modal.await_args.args[0]
            await modal._cb(interaction, ['100000000000001', 'excl'])
            picker = interaction.edit_original_response.await_args.kwargs['view']
            menu = next(item for item in picker.walk_children() if isinstance(item, discord.ui.Select))
            self.assertEqual([(option.label, option.value) for option in menu.options], [('Exclusive', '30')])
            with patch.object(discord.ui.Select, 'values', ['30']):
                await menu.callback(interaction)
            saved = await workspace.settings('category')
            self.assertEqual((saved['source'], saved['category']), ('100000000000001', '30'))

    async def test_same_server_category_requires_a_different_explicit_destination(self):
        self.assertFalse(ClonePanel.endpoint('category', {'source': '1', 'target': '1', 'category': '30'}))
        self.assertTrue(ClonePanel.endpoint('category', {'source': '1', 'target': '1',
                                                          'category': '30', 'destination': '40'}))
        self.assertFalse(ClonePanel.endpoint('category', {'source': '1', 'target': '1',
                                                           'category': '30', 'destination': '30'}))
        src = Channel(30, 'Source', discord.ChannelType.category)
        dst = Channel(40, 'Destination', discord.ChannelType.category)
        video = Channel(31, 'videos', discord.ChannelType.text, 30)
        server = guild(1, [Role(1, '@everyone')], [src, dst, video])
        server.create_text_channel.return_value = Channel(41, 'videos', discord.ChannelType.text, 40)
        cog = Clone(None)
        with self.assertRaises(ValueError):
            await cog.copy_structure(server, server, 30, target_category_id=30)
        server.create_text_channel.assert_not_awaited()
        counts, issues, mapped = await cog.copy_structure(server, server, 30, target_category_id=40)
        self.assertEqual((counts, issues, mapped), ([0, 0, 1], [], [(video, server.create_text_channel.return_value)]))
        self.assertIs(server.create_text_channel.await_args.kwargs['category'], dst)

    async def test_copies_webhook_metadata_with_new_credentials_and_skips_followers(self):
        async with temporary_db():
            raw = [
                {'id': '100', 'name': 'Journal', 'type': 1, 'avatar': 'abc', 'token': 'private-source-token'},
                {'id': '101', 'name': 'Follower', 'type': 2},
                {'id': '102', 'name': 'Application', 'type': 3},
            ]
            source = SimpleNamespace(id=1, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=raw))))
            target = SimpleNamespace(id=2, webhooks=AsyncMock(return_value=[]),
                                     create_webhook=AsyncMock(return_value=SimpleNamespace(id=1000)))
            cog = Clone(None)
            await cog.cog_load()
            with patch.object(discord.Asset, 'read', AsyncMock(return_value=b'avatar')):
                result = await cog.copy_webhooks(source, target)
            self.assertEqual((result.created, result.skipped, result.failed), (1, 2, 0))
            target.create_webhook.assert_awaited_once_with(name='Journal', avatar=b'avatar', reason='Webhook configuration clone')

    async def test_webhook_identity_survives_rename_and_skips_incoming_application(self):
        async with temporary_db():
            metadata = [{'id': '100', 'type': 1, 'name': 'Journal', 'token': 'do-not-copy'},
                        {'id': '101', 'type': 1, 'name': 'Application', 'application_id': '200'}]
            source = SimpleNamespace(id=5, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=metadata))))
            target_hook = SimpleNamespace(id=500, name='Journal')
            target = SimpleNamespace(id=6, webhooks=AsyncMock(side_effect=[[], [target_hook]]),
                                     create_webhook=AsyncMock(return_value=target_hook))
            first = Clone(None)
            await first.cog_load()
            result = await first.copy_webhooks(source, target)
            self.assertEqual((result.created, result.present, result.skipped, result.failed), (1, 0, 1, 0))
            metadata[0]['name'] = 'Renamed'
            result = await Clone(None).copy_webhooks(source, target)
            self.assertEqual((result.created, result.present, result.skipped, result.failed), (0, 1, 1, 0))
            target.create_webhook.assert_awaited_once()

    async def test_webhook_partial_failure_continues_and_releases_rejected_reservation(self):
        async with temporary_db():
            bad = discord.HTTPException(SimpleNamespace(status=400, reason='Bad Request'), 'unsupported')
            payload = [{'id': '100', 'type': 1, 'name': 'Bad'}, {'id': '101', 'type': 1, 'name': 'Good'}]
            source = SimpleNamespace(id=5, _state=SimpleNamespace(http=SimpleNamespace(
                channel_webhooks=AsyncMock(return_value=payload))))
            new = SimpleNamespace(id=500)
            target = SimpleNamespace(id=6, webhooks=AsyncMock(return_value=[]),
                                     create_webhook=AsyncMock(side_effect=[bad, new]))
            cog = Clone(None)
            await cog.cog_load()
            result = await cog.copy_webhooks(source, target)
            self.assertEqual((result.created, result.failed), (1, 1))
            self.assertIn('Discord rejected', result.summary())
            self.assertIsNone(await db.fetchone('SELECT 1 FROM clone_webhook_map WHERE source_hook=100'))

    async def test_media_checkpoint_survives_a_new_cog(self):
        async with temporary_db():
            attachment = SimpleNamespace(url='https://cdn.discordapp.com/a/test.png?ex=first', filename='test.png', size=20)
            message = SimpleNamespace(id=42, attachments=[attachment], embeds=[], content='')
            async def history(**kwargs):
                yield message
            target = SimpleNamespace(id=100, guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
            source = SimpleNamespace(id=50, history=history)
            cog = Clone(None)
            await cog.cog_load()
            with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'image')):
                for signature in ('first', 'second'):
                    cog.media_access = AsyncMock(return_value=True)
                    attachment.url = f'https://cdn.discordapp.com/a/test.png?ex={signature}'
                    await cog.copy_media(source, target, 1, 'x', asyncio.Event())
                    cog = Clone(None)
            target.send.assert_awaited_once()

    async def test_uncertain_media_send_is_not_replayed_after_restart(self):
        async with temporary_db():
            attachment = SimpleNamespace(url='https://cdn.discordapp.com/a/test.png', filename='test.png', size=20)
            message = SimpleNamespace(id=42, attachments=[attachment], embeds=[], content='')
            async def history(**kwargs):
                yield message
            source = SimpleNamespace(id=50, history=history)
            target = SimpleNamespace(id=100, guild=SimpleNamespace(filesize_limit=100),
                                     send=AsyncMock(side_effect=asyncio.TimeoutError()))
            cog = Clone(None)
            await cog.cog_load()
            with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'image')):
                for _ in range(2):
                    cog.media_access = AsyncMock(return_value=True)
                    self.assertEqual(await cog.copy_media(source, target, 1, 'x', asyncio.Event()),
                                     (0, 0, 1, False))
                    cog = Clone(None)
            target.send.assert_awaited_once()

    async def test_category_setup_resolves_unique_source_name_and_passes_naming(self):
        source = guild(1, [Role(1, '@everyone')], [Channel(31, 'Exclusive', discord.ChannelType.category)])
        target = guild(2, [Role(2, '@everyone')], [])
        cog = Clone(SimpleNamespace(get_guild={1: source, 2: target}.get))
        cog.structure_access = AsyncMock(return_value=True)
        cog.confirm_clone = AsyncMock()
        ctx = SimpleNamespace(author=SimpleNamespace(id=10), send=AsyncMock())
        rename = media_naming('Liability', 'prefix', 2, 1, 'keep')
        await cog.category_setup(ctx, 1, 2, 'exclusive', 41, options='webhooks', naming=rename)
        cog.confirm_clone.assert_awaited_once_with(ctx, 1, 2, 31, {'webhooks'}, target_category_id=41, naming=rename)
        source.fetch_channels.return_value.append(Channel(32, 'EXCLUSIVE', discord.ChannelType.category))
        await cog.category_setup(ctx, 1, 2, 'exclusive')
        ctx.send.assert_awaited_once()
        self.assertEqual(cog.confirm_clone.await_count, 1)

    async def test_category_videos_share_the_same_numbering_across_channels(self):
        import itertools
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        sequence = itertools.count()
        naming = media_naming('Liability', 'prefix', 2, 1, 'keep')
        async def history(**kwargs):
            yield SimpleNamespace(content='', embeds=[], attachments=[
                SimpleNamespace(url='https://cdn.discordapp.com/a/video.mp4', filename='video.mp4', size=3)])
        first = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        second = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'mp4')):
            await cog.copy_media(SimpleNamespace(history=history), first, 9, 'Liability', asyncio.Event(),
                                 video_only=True, sequence=sequence, naming=naming)
            await cog.copy_media(SimpleNamespace(history=history), second, 9, 'Liability', asyncio.Event(),
                                 video_only=True, sequence=sequence, naming=naming)
        self.assertEqual(first.send.await_args.kwargs['file'].filename, 'Liability01.mp4')
        self.assertEqual(second.send.await_args.kwargs['file'].filename, 'Liability02.mp4')

    async def test_copies_category_into_existing_target_category(self):
        source_category = Channel(30, 'Source', discord.ChannelType.category)
        source_text = Channel(31, 'help', discord.ChannelType.text, 30)
        target_category = Channel(40, 'Destination', discord.ChannelType.category)
        source = guild(1, [Role(1, '@everyone')], [source_category, source_text])
        target = guild(10, [Role(10, '@everyone')], [target_category])
        target.create_text_channel.return_value = Channel(41, 'help', discord.ChannelType.text, 40)
        counts, problems, _ = await Clone(None).copy_structure(source, target, 30, target_category_id=40)
        self.assertEqual((counts, problems), ([0, 0, 1], []))
        target.create_category.assert_not_awaited()
        self.assertIs(target.create_text_channel.await_args.kwargs['category'], target_category)

    def test_media_rename_modes_and_extension(self):
        self.assertEqual(media_filename(media_naming('name', 'suffix', 3, 7, 'keep'), 1, '.mov'), '008_name.mov')
        self.assertEqual(media_filename(media_naming('name', 'replace', 2, 1, 'mp4'), 0, '.mov'), 'name.mp4')
        self.assertEqual(media_filename(media_naming('name', 'numbered', 2, 1, 'keep'), 2, '.webm'), '03.webm')
        with self.assertRaises(ValueError):
            media_naming('name', 'prefix', 100, 1, 'keep')

    async def test_reuses_compatible_role_and_clones_channels(self):
        source_default, source_role = Role(1, '@everyone'), Role(2, 'Members', 1024)
        target_default, target_role = Role(10, '@everyone'), Role(20, 'Members', 1024)
        category = Channel(30, 'Support', discord.ChannelType.category, overwrites={source_default: discord.PermissionOverwrite(view_channel=False)})
        text = Channel(31, 'help', discord.ChannelType.text, 30, {source_role: discord.PermissionOverwrite(view_channel=True)})
        source, target = guild(1, [source_default, source_role], [category, text]), guild(10, [target_default, target_role], [])
        target_category = Channel(40, 'Support', discord.ChannelType.category)
        target.create_category.return_value = target_category
        target.create_text_channel.return_value = Channel(41, 'help', discord.ChannelType.text, 40)
        counts, issues, mapped = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 1, 1])
        self.assertFalse(issues)
        self.assertEqual(mapped, [(text, target.create_text_channel.return_value)])
        target.create_role.assert_not_awaited()
        self.assertIn(target_default, target.create_category.await_args.kwargs['overwrites'])
        self.assertIn(target_role, target.create_text_channel.await_args.kwargs['overwrites'])
        self.assertIs(target_category, target.create_text_channel.await_args.kwargs['category'])

    async def test_category_clones_only_used_roles_in_source_order(self):
        default, low, high, unused = [Role(i, str(i)) for i in (1, 2, 3, 4)]
        cat = Channel(30, 'Category', discord.ChannelType.category)
        ch = Channel(31, 'General', discord.ChannelType.text, 30, {
            low: discord.PermissionOverwrite(view_channel=True),
            high: discord.PermissionOverwrite(send_messages=False),
        })
        source = guild(1, [default, low, high, unused], [cat, ch])
        target = guild(10, [Role(10, '@everyone')], [])
        low_copy, high_copy = Role(20, '2'), Role(21, '3')
        target.create_role.side_effect = [low_copy, high_copy]
        target.me = SimpleNamespace(top_role=SimpleNamespace(position=5), guild_permissions=discord.Permissions(administrator=True))
        target.edit_role_positions = AsyncMock()
        target.create_category.return_value = Channel(40, 'Category', discord.ChannelType.category)
        counts, issues, _ = await Clone(None).copy_structure(source, target, 30)
        self.assertEqual(counts, [2, 1, 1])
        self.assertFalse(issues)
        self.assertEqual(target.edit_role_positions.await_args.kwargs['positions'], {low_copy: 1, high_copy: 2})

    async def test_maps_same_bot_managed_role_and_skips_only_unmapped_allows(self):
        default, bot_role, absent = Role(1, 'default'), Role(2, 'Bot', managed=True), Role(3, 'Absent', managed=True)
        bot_role.tags = SimpleNamespace(bot_id=99)
        match = Role(20, 'Different label', managed=True)
        match.tags = SimpleNamespace(bot_id=99)
        ch = Channel(31, 'General', discord.ChannelType.text, overwrites={
            bot_role: discord.PermissionOverwrite(view_channel=False),
            absent: discord.PermissionOverwrite(send_messages=True),
        })
        source = guild(1, [default, bot_role, absent], [ch])
        target = guild(10, [Role(10, 'default'), match], [])
        counts, issues, _ = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 1])
        self.assertEqual(len(issues), 1)
        self.assertIs(target.create_text_channel.await_args.kwargs['overwrites'][match].view_channel, False)

    async def test_server_copy_reports_in_dm_and_continues_after_channel_failure(self):
        permissions = discord.Permissions(manage_channels=True, manage_roles=True)
        actor = SimpleNamespace(id=99, guild_permissions=permissions, send=AsyncMock())
        actor.send.return_value.edit = AsyncMock()
        source = SimpleNamespace(id=1, name='Source', me=actor, fetch_member=AsyncMock(return_value=actor))
        target = SimpleNamespace(id=2, name='Target', me=actor, fetch_member=AsyncMock(return_value=actor))
        guilds = {1: source, 2: target}
        bot = SimpleNamespace(get_guild=guilds.get, is_owner=AsyncMock(return_value=True))
        ctx = SimpleNamespace(author=actor, send=AsyncMock())
        interaction = SimpleNamespace(user=actor, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(edit=AsyncMock()))
        source_ch = Channel(20, 'First', discord.ChannelType.text)
        second_ch = Channel(21, 'Second', discord.ChannelType.text)
        target_ch = Channel(30, 'First', discord.ChannelType.text)
        second_target = Channel(31, 'Second', discord.ChannelType.text)
        cog = Clone(bot)
        cog.copy_structure = AsyncMock(return_value=([0, 0, 0], [], [(source_ch, target_ch), (second_ch, second_target)]))
        cog.media_access = AsyncMock(return_value=True)
        cog.copy_media = AsyncMock(side_effect=[discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'no'),
                                               (1, 0, 0, False)])
        with patch('cogs.clone.send_confirm', new_callable=AsyncMock) as confirm:
            await cog.confirm_clone(ctx, 1, 2, None, {'messages'})
            await confirm.await_args.args[3](interaction)
        self.assertEqual(cog.copy_media.await_count, 2)
        actor.send.assert_awaited_once()
        actor.send.return_value.edit.assert_awaited_once()
        interaction.message.edit.assert_not_awaited()

    async def test_stop_prevents_structure_writes(self):
        source = guild(1, [Role(1, 'default')], [Channel(31, 'General', discord.ChannelType.text)])
        target = guild(10, [Role(10, 'default')], [])
        stop = asyncio.Event()
        stop.set()
        await Clone(None).copy_structure(source, target, stop=stop)
        target.create_text_channel.assert_not_awaited()

    async def test_creates_forum_and_stage_channels(self):
        forum = Channel(31, 'Forum', discord.ChannelType.forum)
        stage = Channel(32, 'Stage', discord.ChannelType.stage_voice)
        stage.bitrate, stage.user_limit = 128000, 13
        source = guild(1, [Role(1, 'default')], [forum, stage])
        target = guild(10, [Role(10, 'default')], [])
        target.create_forum = AsyncMock(return_value=Channel(51, 'Forum', discord.ChannelType.forum))
        target.create_stage_channel = AsyncMock(return_value=Channel(52, 'Stage', discord.ChannelType.stage_voice))
        counts, issues, _ = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 2])
        self.assertFalse(issues)
        self.assertEqual(target.create_stage_channel.await_args.kwargs['bitrate'], target.bitrate_limit)
        target.create_forum.assert_awaited_once()

    async def test_destination_missing_member_allow_is_omitted_but_deny_is_not(self):
        class Missing:
            id = 123
        missing = Missing()
        allow = Channel(31, 'Allow', discord.ChannelType.text, overwrites={missing: discord.PermissionOverwrite(view_channel=True)})
        deny = Channel(32, 'Deny', discord.ChannelType.text, overwrites={missing: discord.PermissionOverwrite(view_channel=False)})
        source = guild(1, [Role(1, 'default')], [allow, deny])
        target = guild(10, [Role(10, 'default')], [])
        target.fetch_member = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'missing'))
        counts, issues, _ = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 1])
        self.assertEqual(len(issues), 2)
        target.create_text_channel.assert_awaited_once()

    async def test_bot_keeps_access_when_everyone_is_denied(self):
        class BotMember:
            guild_permissions = discord.Permissions(view_channel=True, manage_channels=True, send_messages=True)
        default = Role(1, 'default')
        source = guild(1, [default], [Channel(31, 'Private', discord.ChannelType.text,
                       overwrites={default: discord.PermissionOverwrite(view_channel=False)})])
        target = guild(10, [Role(10, 'default')], [])
        target.me = BotMember()
        counts, issues, _ = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 1])
        self.assertFalse(issues)
        overwrites = target.create_text_channel.await_args.kwargs['overwrites']
        self.assertIs(overwrites[target.default_role].view_channel, False)
        self.assertIs(overwrites[target.me].view_channel, True)

    async def test_news_falls_back_when_feature_is_absent(self):
        source = guild(1, [Role(1, 'default')], [Channel(31, 'news', discord.ChannelType.news)])
        target = guild(10, [Role(10, 'default')], [])
        target.features = []
        counts, issues, _ = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 1])
        self.assertFalse(target.create_text_channel.await_args.kwargs['news'])
        self.assertTrue(issues)

    async def test_unmapped_overwrite_never_falls_back_to_everyone(self):
        source_default, private = Role(1, '@everyone'), Role(2, 'Private', 1024, managed=True)
        target_default = Role(10, '@everyone')
        source = guild(1, [source_default, private], [Channel(31, 'private', discord.ChannelType.text, overwrites={private: discord.PermissionOverwrite(view_channel=False)})])
        target = guild(10, [target_default], [])
        counts, issues, mapped = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 0])
        self.assertTrue(issues)
        target.create_text_channel.assert_not_awaited()

    async def test_ambiguous_roles_are_not_used(self):
        source_default, source_role = Role(1, '@everyone'), Role(2, 'Private', 1024)
        target_roles = [Role(10, '@everyone'), Role(20, 'Private', 1024), Role(21, 'Private', 1024)]
        source = guild(1, [source_default, source_role], [Channel(31, 'private', discord.ChannelType.text, overwrites={source_role: discord.PermissionOverwrite(view_channel=False)})])
        target = guild(10, target_roles, [])
        counts, issues, mapped = await Clone(None).copy_structure(source, target)
        self.assertEqual(counts, [0, 0, 0])
        self.assertEqual(len(issues), 2)
        target.create_text_channel.assert_not_awaited()
        self.assertTrue(Clone.clone.checks and Clone.clone_server.checks and Clone.clone_category.checks)

    async def test_clone_options_preserve_safe_mapping_and_allow_explicit_duplicates(self):
        source_default, source_role = Role(1, '@everyone'), Role(2, 'Private', 1024)
        target_default = Role(10, '@everyone')
        source_channel = Channel(31, 'private', discord.ChannelType.text, overwrites={source_role: discord.PermissionOverwrite(view_channel=False)})
        source = guild(1, [source_default, source_role], [source_channel])
        existing = Channel(40, 'private', discord.ChannelType.text)
        target = guild(10, [target_default], [existing])
        counts, issues, _ = await Clone(None).copy_structure(source, target, options={'noroles', 'duplicates'})
        self.assertEqual(counts, [0, 0, 0])
        self.assertTrue(issues)
        target.create_text_channel.assert_not_awaited()
        target.create_text_channel.return_value = Channel(41, 'private', discord.ChannelType.text)
        counts, _, _ = await Clone(None).copy_structure(source, target, options={'noroles', 'duplicates', 'nopermissions'})
        self.assertEqual(counts, [0, 0, 1])
        self.assertEqual(target.create_text_channel.await_args.kwargs['overwrites'], {})

    async def test_media_copy_rechecks_access_and_deduplicates(self):
        attachment = SimpleNamespace(url='https://cdn.discordapp.com/a/test.png', filename='test.png', size=20)
        large = SimpleNamespace(url='https://cdn.discordapp.com/a/video.mp4', filename='video.mp4', size=999999)
        message = SimpleNamespace(attachments=[attachment, large], embeds=[], content=attachment.url)
        self.assertEqual(len(media_urls(message)), 2)
        async def history(**kwargs):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'image')):
            result = await cog.copy_media(source, target, 1, 'prefix', asyncio.Event())
        self.assertEqual(result, (1, 1, 0, False))
        self.assertEqual(target.send.await_count, 2)
        self.assertEqual(target.send.await_args_list[0].kwargs['file'].filename, 'prefix01.png')

    async def test_media_copy_does_not_send_after_access_is_lost(self):
        message = SimpleNamespace(attachments=[SimpleNamespace(url='https://cdn.discordapp.com/a/a.png', filename='a.png', size=1)], embeds=[], content='')
        async def history(**kwargs):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(side_effect=[True, True, False])
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'image')):
            result = await cog.copy_media(source, target, 1, 'x', asyncio.Event())
        self.assertEqual(result, (0, 0, 0, True))
        target.send.assert_not_awaited()

    async def test_category_media_copies_video_only(self):
        message = SimpleNamespace(attachments=[
            SimpleNamespace(url='https://cdn.discordapp.com/a/a.png', filename='a.png', size=1),
            SimpleNamespace(url='https://cdn.discordapp.com/a/a.mp4', filename='a.mp4', size=1)], embeds=[], content='')
        async def history(**kwargs):
            yield message
        source = SimpleNamespace(history=history)
        target = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'video')):
            result = await cog.copy_media(source, target, 1, 'x', asyncio.Event(), video_only=True)
        self.assertEqual(result, (1, 0, 0, False))
        self.assertEqual(target.send.await_args.kwargs['file'].filename, 'x01.mp4')

    async def test_paid_video_distribution_alternates_pairs(self):
        files = [SimpleNamespace(url=f'https://cdn.discordapp.com/a/{n}.mp4', filename=f'{n}.mp4', size=1) for n in range(5)]
        async def history(**kwargs):
            yield SimpleNamespace(attachments=files, embeds=[], content='')
        channel = SimpleNamespace(type=discord.ChannelType.text, history=history)
        source = SimpleNamespace(fetch_channels=AsyncMock(return_value=[channel]))
        destination1 = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        destination2 = SimpleNamespace(guild=SimpleNamespace(filesize_limit=100), send=AsyncMock())
        cog = Clone(None)
        cog.media_access = AsyncMock(return_value=True)
        with patch('cogs.clone.fetch_public', AsyncMock(return_value=b'video')):
            result = await cog.distribute_videos(source, (destination1, destination2), 1, asyncio.Event())
        self.assertEqual(result, (5, 0, 0, False))
        self.assertEqual([call.kwargs['file'].filename for call in destination1.send.await_args_list],
                         ['liability01.mp4', 'liability02.mp4', 'liability05.mp4'])
        self.assertEqual([call.kwargs['file'].filename for call in destination2.send.await_args_list],
                         ['liability03.mp4', 'liability04.mp4'])


class CloneHideTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.state = None
        actor = SimpleNamespace(id=5, guild_permissions=SimpleNamespace(manage_channels=True))
        self.actor = actor
        self.channel = SimpleNamespace(id=20, name='room', permissions_for=lambda _: SimpleNamespace(manage_channels=True),
            overwrites_for=lambda _: discord.PermissionOverwrite(view_channel=self.state, send_messages=False), set_permissions=AsyncMock())
        self.guild = SimpleNamespace(id=10, me=actor, default_role=object(), text_channels=[self.channel],
            fetch_member=AsyncMock(return_value=actor), fetch_channel=AsyncMock(return_value=self.channel))
        self.bot = SimpleNamespace(get_guild=lambda _: self.guild, is_owner=AsyncMock(return_value=True))
        self.cog = Clone(self.bot)
        await self.cog.cog_load()
        self.ctx = SimpleNamespace(author=actor, send=AsyncMock())
        self.interaction = SimpleNamespace(user=actor, response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                           message=SimpleNamespace(edit=AsyncMock()), edit_original_response=AsyncMock())

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.previous)
        self.directory.cleanup()

    async def test_uncertain_hide_can_restore_original_visibility(self):
        async def uncertain(*args, **kwargs):
            self.state = False
            raise asyncio.TimeoutError()
        self.channel.set_permissions.side_effect = uncertain
        with patch('cogs.clone.send_confirm', AsyncMock()) as confirm:
            await Clone.hide.callback(self.cog, self.ctx, 10, 1)
            await confirm.await_args.args[3](self.interaction)
        self.assertIsNotNone(await db.fetchone('SELECT 1 FROM clone_hidden_channels WHERE channel_id=?', 20))
        self.channel.set_permissions.side_effect = None
        with patch('cogs.clone.send_confirm', AsyncMock()) as confirm:
            await Clone.unhide.callback(self.cog, self.ctx, 10)
            await confirm.await_args.args[3](self.interaction)
        overwrite = self.channel.set_permissions.await_args.kwargs['overwrite']
        self.assertIsNone(overwrite.view_channel)
        self.assertFalse(overwrite.send_messages)
        self.assertIsNone(await db.fetchone('SELECT 1 FROM clone_hidden_channels WHERE channel_id=?', 20))


if __name__ == '__main__':
    unittest.main()
