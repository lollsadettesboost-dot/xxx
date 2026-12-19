import re
import discord
from discord import ui
from discord.ext import commands
from cogs.help import show_usage
from utils import db
from utils import emojis as E
from utils.ui import error
from utils.components import button, row, panel, Owned


class Automation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.responders, self.reacts = {}, {}  # guild -> {keyword: ...}

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS autoresponders (guild_id INTEGER, keyword TEXT, response TEXT, delete_after INTEGER, PRIMARY KEY (guild_id, keyword));
        CREATE TABLE IF NOT EXISTS autoreacts (guild_id INTEGER, keyword TEXT, emoji TEXT, PRIMARY KEY (guild_id, keyword));
        """)
        await db.conn.commit()
        for g, k, r, d in await db.fetchall("SELECT * FROM autoresponders"):
            self.responders.setdefault(g, {})[k] = (r, d)
        for g, k, e in await db.fetchall("SELECT * FROM autoreacts"):
            self.reacts.setdefault(g, {})[k] = e

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    # ---------------- autoresponder
    @commands.group(name="autoresponder", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def autoresponder(self, ctx):
        """Auto-respond to message keywords."""
        await ctx.invoke(self.bot.get_command("help"), command="autoresponder")

    @autoresponder.command(name="create", extras={"perm": "Manage Server", "usage": "autoresponder create <keyword> <response>"})
    @commands.has_permissions(manage_guild=True)
    async def ar_create(self, ctx, keyword: str, *, response: str):
        """Create an autoresponder."""
        keyword = keyword.lower()
        if len(self.responders.get(ctx.guild.id, {})) >= 50:
            return await ctx.send(view=error("You can have up to 50 autoresponders."))
        s = Owned(ctx)

        def choose(delete):
            async def cb(i):
                await db.execute("INSERT OR REPLACE INTO autoresponders VALUES (?, ?, ?, ?)", i.guild_id, keyword, response, 10 if delete else 0)
                self.responders.setdefault(i.guild_id, {})[keyword] = (response, 10 if delete else 0)
                await i.response.edit_message(view=panel(ui.TextDisplay(f"{E.TICK} | autoresponder `{keyword}` created."), timeout=None))
            return s.guard(cb)
        await ctx.send(view=panel(ui.TextDisplay("Should the bot delete its response\nautomatically after 10 seconds?"),
                                  row(button("Yes", choose(True), discord.ButtonStyle.success), button("No", choose(False), discord.ButtonStyle.danger))))

    @autoresponder.command(name="remove", extras={"perm": "Manage Server", "usage": "autoresponder remove <keyword>"})
    @commands.has_permissions(manage_guild=True)
    async def ar_remove(self, ctx, keyword: str):
        """Remove an autoresponder."""
        keyword = keyword.lower()
        if keyword not in self.responders.get(ctx.guild.id, {}):
            return await ctx.send(view=error(f"No autoresponder named `{keyword}`."))
        await db.execute("DELETE FROM autoresponders WHERE guild_id=? AND keyword=?", ctx.guild.id, keyword)
        self.responders[ctx.guild.id].pop(keyword, None)
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} | autoresponder `{keyword}` removed."), timeout=None))

    @autoresponder.command(name="list", extras={"perm": "None"})
    async def ar_list(self, ctx):
        """List autoresponders."""
        items = self.responders.get(ctx.guild.id, {})
        body = "\n".join(f"`{n}.` **{k}** → {v[0][:80]}{' *(auto-delete)*' if v[1] else ''}" for n, (k, v) in enumerate(items.items(), 1))
        await ctx.send(view=panel(ui.TextDisplay(f"### Your Autoresponders\n{body or 'No autoresponders configured for this server.'}\n-# Automatic responses at your command!"), timeout=None))

    # ---------------- autoreact
    @commands.group(name="autoreact", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def autoreact(self, ctx):
        """Auto-react to message keywords."""
        await ctx.invoke(self.bot.get_command("help"), command="autoreact")

    @autoreact.command(name="create", extras={"perm": "Manage Server", "usage": "autoreact create <keyword> <emoji>"})
    @commands.has_permissions(manage_guild=True)
    async def re_create(self, ctx, keyword: str, emoji: str):
        """Create an autoreact."""
        keyword = keyword.lower()
        try:
            await ctx.message.add_reaction(emoji)  # check ki emoji valid hai
        except discord.HTTPException:
            return await show_usage(ctx)
        await db.execute("INSERT OR REPLACE INTO autoreacts VALUES (?, ?, ?)", ctx.guild.id, keyword, emoji)
        self.reacts.setdefault(ctx.guild.id, {})[keyword] = emoji
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} | autoreact `{keyword}` created with {emoji}."), timeout=None))

    @autoreact.command(name="remove", extras={"perm": "Manage Server", "usage": "autoreact remove <keyword>"})
    @commands.has_permissions(manage_guild=True)
    async def re_remove(self, ctx, keyword: str):
        """Remove an autoreact."""
        keyword = keyword.lower()
        if keyword not in self.reacts.get(ctx.guild.id, {}):
            return await ctx.send(view=error(f"No autoreact named `{keyword}`."))
        await db.execute("DELETE FROM autoreacts WHERE guild_id=? AND keyword=?", ctx.guild.id, keyword)
        self.reacts[ctx.guild.id].pop(keyword, None)
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} | autoreact `{keyword}` removed."), timeout=None))

    @autoreact.command(name="list", extras={"perm": "None"})
    async def re_list(self, ctx):
        """List autoreacts."""
        items = self.reacts.get(ctx.guild.id, {})
        body = "\n".join(f"`{n}.` **{k}** → {v}" for n, (k, v) in enumerate(items.items(), 1))
        await ctx.send(view=panel(ui.TextDisplay(f"### Autoreacts\n{body or 'No autoreacts configured for this server.'}"), timeout=None))

    # ---------------- engine
    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot or not m.content:
            return
        low = m.content.lower().strip()
        resp = self.responders.get(m.guild.id, {}).get(low)
        if resp:
            try:
                await m.channel.send(resp[0], delete_after=resp[1] or None, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False))
            except discord.HTTPException:
                pass
        for k, emoji in self.reacts.get(m.guild.id, {}).items():
            if re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low):
                try:
                    await m.add_reaction(emoji)
                except discord.HTTPException:
                    pass


async def setup(bot):
    await bot.add_cog(Automation(bot))
