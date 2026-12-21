import os
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import sep, link_row, SUPPORT_URL, DOCS_URL, WHITE
from utils.banners import banner

DEFAULT_PREFIX = (os.getenv("DEFAULT_PREFIX") or ",")
MIN_MEMBERS = int(os.getenv("MIN_GUILD_MEMBERS") or "30")  # 0 = check band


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


def small_server_view(bot) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(
        banner("liability"),
        ui.TextDisplay(f"> **{bot.user.name} needs more than {MIN_MEMBERS} members to stay in a server.**\n"
                       f"> Please invite me again once the server has at least {MIN_MEMBERS + 1} members."),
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
        small = MIN_MEMBERS > 0 and (guild.member_count or 0) <= MIN_MEMBERS
        onboarding = self.bot.get_cog("Onboarding")
        if not small and onboarding and await onboarding.send_welcome(guild):
            return
        target = guild.owner
        try:  # jisne bot add kiya usko DM (video jaisa)
            async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.bot_add):
                if entry.target and entry.target.id == self.bot.user.id:
                    target = entry.user
                    break
        except discord.Forbidden:
            pass
        view = small_server_view(self.bot) if small else welcome_view(self.bot, guild)
        sent = False
        try:
            if target:
                await target.send(view=view)
                sent = True
        except discord.HTTPException:
            pass
        if small:
            if not sent:  # DM band hai to kisi writable channel mein bhej do, phir leave
                ch = guild.system_channel or next((c for c in guild.text_channels if c.permissions_for(guild.me).send_messages), None)
                try:
                    if ch:
                        await ch.send(view=view)
                except discord.HTTPException:
                    pass
            await guild.leave()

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
