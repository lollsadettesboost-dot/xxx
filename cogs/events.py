import os
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import sep, link_row, SUPPORT_URL, DOCS_URL, WHITE
from utils.banners import banner

DEFAULT_PREFIX = (os.getenv("DEFAULT_PREFIX") or ",")


def welcome_view(bot, guild) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(
        banner("liability"),
        ui.TextDisplay(f"> **Thanks** for adding **{bot.user.name}** to **{guild.name}**\n"
                       f"> You can use `{DEFAULT_PREFIX}help` to explore everything I can do!!"),
        sep(),
        ui.TextDisplay(f"-# You can report any issues at my **[Support Server]({SUPPORT_URL})**."),
        sep(),
        link_row(("Support", SUPPORT_URL, None), ("Documentation", DOCS_URL, None)),
    ))
    return view


class Events(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        if guild.id in getattr(self.bot, "bl_guilds", ()) or guild.owner_id in getattr(self.bot, "bl_users", ()):
            return  # blacklisted: devpanel leave karega
        onboarding = self.bot.get_cog("Onboarding")
        if onboarding and await onboarding.send_welcome(guild):
            return
        target = guild.owner
        try:  # jisne bot add kiya usko DM (video jaisa)
            async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.bot_add):
                if entry.target and entry.target.id == self.bot.user.id:
                    target = entry.user
                    break
        except discord.Forbidden:
            pass
        view = welcome_view(self.bot, guild)
        try:
            if target:
                await target.send(view=view)
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        if message.content.strip() in (f"<@{self.bot.user.id}>", f"<@!{self.bot.user.id}>"):
            prefix = await db.get_prefix(message.guild.id) or DEFAULT_PREFIX
            e = discord.Embed(color=WHITE, description=(
                f"> This server uses `{prefix}` as its prefix.\n"
                f"> You can also mention me: {self.bot.user.mention}\n\n"
                f"**Use setprefix to change the server prefix.**"))
            e.set_author(name=f"{self.bot.user.name} here!", icon_url=self.bot.user.display_avatar.url)
            await message.reply(embed=e, mention_author=False)


async def setup(bot):
    await bot.add_cog(Events(bot))
