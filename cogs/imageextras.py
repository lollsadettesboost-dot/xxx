"""Register the extra image effects with the existing image pipeline."""
import re
import asyncio
import io

import aiohttp
import discord
from discord import ui
from discord.ext import commands

from utils.imagefx import EFFECTS
from utils.expression_media import to_gif
from utils.public_fetch import fetch_public
from utils.ui import box, error


class ImageExtras(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.registered = []
        for name, effect in EFFECTS.items():
            if bot.get_command(name):
                continue
            self.register(name, effect)

    def register(self, name, effect):
        async def run(ctx, *, image: str = None):
            if name == 'emojify' and image and not ctx.message.attachments and not ctx.message.reference and not image.startswith(('http://', 'https://')) and not re.search(r'<(?:a?:\w+:|@!?)\d+>', image):
                text = ''.join(f':regional_indicator_{c}: ' if 'a' <= c <= 'z' else '  ' if c == ' ' else c for c in image.lower())
                return await ctx.send(view=box(ui.TextDisplay(f'### Emojify\n{text[:3400]}')), allowed_mentions=discord.AllowedMentions.none())
            images = self.bot.get_cog('Image & Meme Tools')
            if not images:
                return await ctx.send(view=error('Image tools are unavailable.'))
            await images.effect(ctx, image, effect)
        self.bot.add_command(commands.Command(run, name=name, help=f'Apply the {name} image effect.',
                                              extras={'perm': 'None', 'usage': f'{name} [image]'}))
        self.registered.append(name)

    async def cog_unload(self):
        for name in self.registered:
            self.bot.remove_command(name)

    @commands.command(name='img2gif')
    async def img2gif(self, ctx, *, image: str = None):
        """Convert an image or animation to GIF."""
        images = self.bot.get_cog('Image & Meme Tools')
        if not images:
            return await ctx.send(view=error('Image tools are unavailable.'))
        try:
            data = await fetch_public(image) if image and image.startswith(('https://', 'http://')) and not ctx.message.attachments else await images.source(ctx, image)
            converted = await asyncio.to_thread(to_gif, data)
        except (ValueError, OSError, aiohttp.ClientError, asyncio.TimeoutError, discord.HTTPException):
            return await ctx.send(view=error('I could not convert that image.'))
        file = discord.File(io.BytesIO(converted), filename='image.gif')
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.TextDisplay('### Image to GIF'), ui.Separator(),
                                   ui.MediaGallery(discord.MediaGalleryItem(media='attachment://image.gif'))))
        try:
            await ctx.send(view=view, file=file)
        finally:
            file.close()


async def setup(bot):
    await bot.add_cog(ImageExtras(bot))
