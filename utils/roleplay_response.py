"""Roleplay cards and per-pair action counts."""
import discord
from discord import ui

from utils import db, emojis
from utils.ui import neutral_box


async def prepare_counts():
    await db.conn.execute('''CREATE TABLE IF NOT EXISTS roleplay_counts (
        guild_id INTEGER NOT NULL, action TEXT NOT NULL, actor_id INTEGER NOT NULL,
        target_id INTEGER NOT NULL, count INTEGER NOT NULL,
        PRIMARY KEY (guild_id, action, actor_id, target_id))''')
    await db.conn.commit()


def ordinal(number):
    suffix = 'th' if 10 <= number % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    return f'{number}{suffix}'


async def response_view(ctx, name, target, text, image_url=None):
    guild = getattr(ctx, 'guild', None)
    author = ctx.author
    back = bool(guild and target and target.id != author.id and not getattr(target, 'bot', False))
    if back:
        async with db.transaction() as conn:
            async with conn.execute('''INSERT INTO roleplay_counts (guild_id,action,actor_id,target_id,count)
                    VALUES (?,?,?,?,1) ON CONFLICT(guild_id,action,actor_id,target_id)
                    DO UPDATE SET count=count+1 RETURNING count''',
                    (guild.id, name, author.id, target.id)) as cursor:
                count = (await cursor.fetchone())[0]
        text = f'{text.rstrip("!")} for the **{ordinal(count)}** time'
    children = [ui.TextDisplay(f'-# {text}' if back else text)]
    if image_url:
        children.append(ui.MediaGallery(discord.MediaGalleryItem(media=image_url)))
    if back:
        children.extend((ui.Separator(), ui.ActionRow(ui.Button(
            label=f'{name.title()} back', emoji=emojis.UI_ROLEPLAY_BACK, style=discord.ButtonStyle.secondary,
            custom_id=f'rpback:{guild.id}:{name}:{author.id}:{target.id}'))))
    return neutral_box(*children)
