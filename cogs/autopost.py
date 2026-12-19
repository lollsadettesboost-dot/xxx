import os
import random
import aiohttp
import discord
from discord import ui
from discord.ext import commands, tasks
from utils import db
from utils import emojis as E
from utils.ui import qembed, sep, ACCENT, spaced
from utils.components import finish, button, row, panel, header, Owned

CATS = ["Male", "Female", "Anime", "Banners"]
INTERVAL = int(os.getenv("AUTOPOST_INTERVAL") or "300")  # seconds
LIST_DIR = "data/autopost"  # data/autopost/male.txt etc — har line mein ek image URL


def local_urls(cat):
    path = os.path.join(LIST_DIR, f"{cat.lower()}.txt")
    try:
        with open(path) as f:
            return [l.strip() for l in f if l.strip().startswith("http")]
    except OSError:
        return []


class Autopost(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.session = None

    async def cog_load(self):
        os.makedirs(LIST_DIR, exist_ok=True)
        for c in CATS:
            p = os.path.join(LIST_DIR, f"{c.lower()}.txt")
            if not os.path.exists(p):
                open(p, "w").write("# Har line mein ek image URL daalo\n")
        await db.execute("CREATE TABLE IF NOT EXISTS autopost (guild_id INTEGER, category TEXT, channel_id INTEGER, running INTEGER DEFAULT 1, PRIMARY KEY (guild_id, category))")
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        self.poster.change_interval(seconds=INTERVAL)
        self.poster.start()

    async def cog_unload(self):
        self.poster.cancel()
        if self.session:
            await self.session.close()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    async def image(self, cat):
        urls = local_urls(cat)
        if urls:
            return random.choice(urls)
        if cat == "Anime":  # free API, koi key nahi chahiye
            try:
                async with self.session.get("https://api.waifu.pics/sfw/waifu") as r:
                    return (await r.json()).get("url")
            except Exception:
                return None
        return None

    @commands.group(name="autopost", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def autopost(self, ctx):
        """Automatically post images to channels."""
        await ctx.invoke(self.bot.get_command("help"), command="autopost")

    @autopost.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def ap_setup(self, ctx):
        """Assign a channel to each image category."""
        s = Owned(ctx)
        chosen = {}

        def page():
            parts = []
            for c in CATS:
                sel = ui.ChannelSelect(placeholder=f"Set channel for {c}...", channel_types=[discord.ChannelType.text],
                                  default_values=[discord.Object(id=chosen[c])] if c in chosen else [])

                def mk(cat, se):
                    async def cb(i):
                        chosen[cat] = se.values[0].id
                        await i.response.edit_message(view=page())
                    return s.guard(cb)
                sel.callback = mk(c, sel)
                parts.append(row(sel))

            async def save(i):
                if not chosen:
                    return await i.response.send_message("Pick at least one channel.", ephemeral=True)
                for c, ch in chosen.items():
                    await db.execute("INSERT OR REPLACE INTO autopost VALUES (?, ?, ?, 1)", i.guild_id, c, ch)
                await finish(i, "Autopost setup completed successfully.")

            async def cancel(i):
                await finish(i, "Config closed.")
            return panel(ui.TextDisplay(f"# {spaced('AUTOPOST')}"), ui.TextDisplay("> Assign a channel to each image category for the bot to post images."), sep(), *parts,
                         row(button("Save Setup", s.guard(save), discord.ButtonStyle.success), button("Cancel", s.guard(cancel))))
        await ctx.send(view=page())

    @autopost.command(name="config", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def ap_config(self, ctx):
        """Change channels or pause categories."""
        s = Owned(ctx)

        async def main():
            rows = await db.fetchall("SELECT category, channel_id, running FROM autopost WHERE guild_id=?", ctx.guild.id)
            if not rows:
                return panel(ui.TextDisplay("### Not Configured\nRun `autopost setup` first."))
            sel = ui.Select(placeholder="Select a category...", options=[discord.SelectOption(label=c, value=c) for c, _, _ in rows])

            async def pick(i):
                await i.response.edit_message(view=await detail(sel.values[0]))
            sel.callback = s.guard(pick)
            active = sum(1 for r in rows if r[2])
            body = "\n".join(f"{c} — <#{ch}> · {'running' if run else 'paused'}" for c, ch, run in rows)
            return panel(ui.TextDisplay(f"## Autopost Config\n{active} of {len(rows)} categories active — posting every {INTERVAL // 60 or 1} minutes.\n"
                                        f"-# Pick a category to change its channel or disable it.\n\n{body}"), sep(), row(sel),
                         row(button("Close", s.guard(close))))

        async def detail(cat):
            r = await db.fetchone("SELECT channel_id, running FROM autopost WHERE guild_id=? AND category=?", ctx.guild.id, cat)
            ch = ui.ChannelSelect(placeholder="Update channel", channel_types=[discord.ChannelType.text])

            async def upd(i):
                await db.execute("UPDATE autopost SET channel_id=? WHERE guild_id=? AND category=?", ch.values[0].id, i.guild_id, cat)
                await i.response.edit_message(view=panel(ui.TextDisplay(f"{E.TICK} | {cat} will now post to {ch.values[0].mention}.")))
            ch.callback = s.guard(upd)

            async def toggle(i):
                await db.execute("UPDATE autopost SET running=1-running WHERE guild_id=? AND category=?", i.guild_id, cat)
                await i.response.edit_message(view=await detail(cat))

            async def back(i):
                await i.response.edit_message(view=await main())
            return panel(ui.TextDisplay(f"## Autopost Config — {cat}\n**Current channel:** <#{r[0]}>\n**Status:** {'Running' if r[1] else 'Paused'}\n\n"
                                        f"**Update channel**\n-# Pick a new channel to post {cat.lower()} images to, or leave empty to keep the current one."),
                         sep(), row(ch), row(button("Pause" if r[1] else "Resume", s.guard(toggle)), button("Back", s.guard(back)), button("Close", s.guard(close))))

        async def close(i):
            await finish(i, "Config closed.")
        await ctx.send(view=await main())

    @autopost.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def ap_reset(self, ctx):
        """Stop and clear autopost."""
        await db.execute("DELETE FROM autopost WHERE guild_id=?", ctx.guild.id)
        await ctx.send(embed=qembed("Autopost configuration has been reset.", ctx.guild))

    @tasks.loop(seconds=300)
    async def poster(self):
        for gid, cat, chid in await db.fetchall("SELECT guild_id, category, channel_id FROM autopost WHERE running=1"):
            ch = self.bot.get_channel(chid)
            url = ch and await self.image(cat)
            if not url:
                continue
            v = ui.LayoutView(timeout=None)
            v.add_item(ui.Container(ui.MediaGallery(discord.MediaGalleryItem(media=url)), accent_colour=ACCENT))
            try:
                await ch.send(view=v)
            except discord.HTTPException:
                pass

    @poster.before_loop
    async def _b(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Autopost(bot))
