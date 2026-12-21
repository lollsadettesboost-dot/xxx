import asyncio
import re
import sqlite3
import discord
from discord import ui
from discord.ext import commands
from cogs.help import show_usage
from utils import db
from utils import emojis as E
from utils.ui import ACCENT, error, sep
from utils.components import button, row, panel, Owned, TextModal


def responder_view(text):
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Container(ui.TextDisplay(text)))
    return view


class AutoReactView(ui.LayoutView):
    def __init__(self, cog, ctx, page='info'):
        super().__init__(timeout=600)
        self.cog, self.ctx, self.page = cog, ctx, page
        entries = cog.reacts.get(ctx.guild.id, {})
        if page == 'info':
            text = (f'{ctx.author.mention} · This server has {len(entries)} autoreact(s).'
                    if entries else f'{ctx.author.mention} · This server has no autoreacts. Add one with `autoreact add`.')
            setup = ui.Button(label='Set up', emoji=E.UI_SERVER, style=discord.ButtonStyle.secondary)
            setup.callback = self.setup
            parts = [ui.Section(ui.TextDisplay(text), accessory=setup)]
        elif page == 'confirm':
            confirm = ui.Button(label='Confirm', style=discord.ButtonStyle.danger)
            confirm.callback = self.clear
            cancel = ui.Button(label='Cancel', style=discord.ButtonStyle.secondary)
            cancel.callback = self.back_manage
            parts = [ui.TextDisplay('Clear all autoreacts for this server?'), sep(), ui.ActionRow(confirm, cancel)]
        else:
            lines = [f'`{discord.utils.escape_markdown(k)}` → {v}' for k, v in entries.items()]
            body = '\n'.join(lines)[:3000] or '-# Nothing configured yet.'
            controls = ui.ActionRow()
            for label, callback, style, emoji in (
                ('Back', self.back, discord.ButtonStyle.secondary, E.UI_PREVIOUS),
                ('Home', self.home, discord.ButtonStyle.secondary, E.UI_HOME),
                ('Add', self.add, discord.ButtonStyle.success, None),
                ('Clear all', self.confirm, discord.ButtonStyle.danger, None),
            ):
                control = ui.Button(label=label, style=style, emoji=emoji)
                control.callback = callback
                controls.add_item(control)
            parts = [ui.TextDisplay('### Auto reactions'), sep(), ui.TextDisplay(f'**Entries**\n{body}'), sep(), controls]
        self.add_item(ui.Container(*parts, accent_colour=ACCENT))

    async def interaction_check(self, interaction):
        if (interaction.user.id != self.ctx.author.id or interaction.guild_id != self.ctx.guild.id or
                not interaction.user.guild_permissions.manage_guild):
            await interaction.response.send_message('Manage Server permission is required for this panel.', ephemeral=True)
            return False
        return True

    async def setup(self, interaction):
        await interaction.response.send_message(view=AutoReactView(self.cog, self.ctx, 'manage'), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def back(self, interaction):
        await interaction.response.edit_message(view=AutoReactView(self.cog, self.ctx), allowed_mentions=discord.AllowedMentions.none())

    async def back_manage(self, interaction):
        await interaction.response.edit_message(view=AutoReactView(self.cog, self.ctx, 'manage'), allowed_mentions=discord.AllowedMentions.none())

    async def home(self, interaction):
        from cogs.help import main_panel
        await interaction.response.edit_message(view=main_panel(self.ctx), allowed_mentions=discord.AllowedMentions.none())

    async def confirm(self, interaction):
        await interaction.response.edit_message(view=AutoReactView(self.cog, self.ctx, 'confirm'))

    async def clear(self, interaction):
        await interaction.response.defer()
        try:
            async with self.cog.react_lock:
                await db.execute('DELETE FROM autoreacts WHERE guild_id=?', self.ctx.guild.id)
                self.cog.reacts.pop(self.ctx.guild.id, None)
        except sqlite3.Error:
            return await interaction.followup.send('Could not clear autoreacts. Please try again.', ephemeral=True)
        await interaction.edit_original_response(view=AutoReactView(self.cog, self.ctx, 'manage'),
                                                 allowed_mentions=discord.AllowedMentions.none())

    async def add(self, interaction):
        async def submit(i, values):
            if not await self.interaction_check(i):
                return
            keyword, emoji = (value.strip() for value in values)
            if not keyword or len(keyword) > 100 or not emoji or len(emoji) > 100:
                return await i.response.send_message('Enter a keyword and an emoji.', ephemeral=True)
            await i.response.defer()
            try:
                await self.ctx.message.add_reaction(emoji)
            except discord.HTTPException:
                return await i.followup.send('I could not use that emoji.', ephemeral=True)
            try:
                async with self.cog.react_lock:
                    await db.execute('INSERT OR REPLACE INTO autoreacts VALUES (?, ?, ?)', i.guild_id, keyword.lower(), emoji)
                    self.cog.reacts.setdefault(i.guild_id, {})[keyword.lower()] = emoji
            except sqlite3.Error:
                return await i.followup.send('Could not save the autoreact. Please try again.', ephemeral=True)
            await i.edit_original_response(view=AutoReactView(self.cog, self.ctx, 'manage'),
                                           allowed_mentions=discord.AllowedMentions.none())
        await interaction.response.send_modal(TextModal('Add Auto Reaction',
                                              [('Keyword', None, False, True, None, 100),
                                               ('Emoji', None, False, True, None, 100)], submit))


class Automation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.responders, self.reacts = {}, {}  # guild -> {keyword: ...}
        self.phrase_responders = {}  # guild -> {trigger: (response, exact)}
        self.reaction_triggers = {}  # guild -> [(trigger, emoji)]
        self.trigger_lock = asyncio.Lock()
        self.react_lock = asyncio.Lock()
        self.stickies = {}  # channel -> (guild, content, message)
        self.sticky_locks = {}

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS autoresponders (guild_id INTEGER, keyword TEXT, response TEXT, delete_after INTEGER, PRIMARY KEY (guild_id, keyword));
        CREATE TABLE IF NOT EXISTS autoreacts (guild_id INTEGER, keyword TEXT, emoji TEXT, PRIMARY KEY (guild_id, keyword));
        CREATE TABLE IF NOT EXISTS phrase_responders (guild_id INTEGER, trigger TEXT, response TEXT, exact INTEGER,
                                                       PRIMARY KEY (guild_id, trigger));
        CREATE TABLE IF NOT EXISTS sticky_messages (channel_id INTEGER PRIMARY KEY, guild_id INTEGER, content TEXT, message_id INTEGER);
        CREATE TABLE IF NOT EXISTS reaction_triggers (guild_id INTEGER, trigger TEXT, emoji TEXT,
                                                       PRIMARY KEY (guild_id, trigger, emoji));
        """)
        await db.conn.commit()
        for g, k, r, d in await db.fetchall("SELECT * FROM autoresponders"):
            self.responders.setdefault(g, {})[k] = (r, d)
        for g, k, e in await db.fetchall("SELECT * FROM autoreacts"):
            self.reacts.setdefault(g, {})[k] = e
        for g, trigger, response, exact in await db.fetchall("SELECT guild_id, trigger, response, exact FROM phrase_responders"):
            self.phrase_responders.setdefault(g, {})[trigger] = (response, bool(exact))
        for channel_id, guild_id, content, message_id in await db.fetchall("SELECT channel_id, guild_id, content, message_id FROM sticky_messages"):
            self.stickies[channel_id] = (guild_id, content, message_id)
        for guild_id, trigger, emoji in await db.fetchall("SELECT guild_id, trigger, emoji FROM reaction_triggers ORDER BY rowid"):
            self.reaction_triggers.setdefault(guild_id, []).append((trigger, emoji))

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
                await i.response.edit_message(view=panel(ui.TextDisplay(f"{E.TICK} · autoresponder `{keyword}` created."), timeout=None))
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
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · autoresponder `{keyword}` removed."), timeout=None))

    @autoresponder.command(name="list", extras={"perm": "None"})
    async def ar_list(self, ctx):
        """List autoresponders."""
        items = self.responders.get(ctx.guild.id, {})
        body = "\n".join(f"`{n}.` **{k}** → {v[0][:80]}{' *(auto-delete)*' if v[1] else ''}" for n, (k, v) in enumerate(items.items(), 1))
        await ctx.send(view=panel(ui.TextDisplay(f"### Your Autoresponders\n{body or 'No autoresponders configured for this server.'}\n-# Automatic responses at your command!"), timeout=None))

    # ---------------- phrase-based autoresponder
    @commands.group(name="autorespond", invoke_without_command=True, case_insensitive=True,
                    extras={"perm": "Manage Server", "usage": "autorespond add <trigger> | <response>"})
    async def autorespond(self, ctx):
        """Manage phrase-based automatic responses."""
        await ctx.invoke(self.bot.get_command("help"), command="autorespond")

    @autorespond.command(name="add", extras={"perm": "Manage Server", "usage": "autorespond add [--exact] <trigger> | <response>"})
    @commands.has_permissions(manage_guild=True)
    async def phrase_add(self, ctx, *, spec: str):
        """Add a phrase response; --exact requires the entire message to match."""
        parts = spec.split("|", 1)
        if len(parts) != 2:
            return await show_usage(ctx)
        trigger, response = (part.strip() for part in parts)
        exact = trigger.lower() == "--exact" or trigger.lower().startswith("--exact ")
        if exact:
            trigger = trigger[len("--exact"):].strip()
        trigger = trigger.lower()
        if not trigger or not response or len(trigger) > 200 or len(response) > 1900:
            return await show_usage(ctx)
        existing = self.phrase_responders.setdefault(ctx.guild.id, {})
        if trigger not in existing and len(existing) >= 50:
            return await ctx.send(view=error("You can have up to 50 phrase responders."))
        await db.execute("INSERT OR REPLACE INTO phrase_responders VALUES (?, ?, ?, ?)", ctx.guild.id, trigger, response, int(exact))
        existing[trigger] = (response, exact)
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · Phrase responder `{trigger}` saved."), timeout=None))

    @autorespond.command(name="remove", aliases=["delete"], extras={"perm": "Manage Server", "usage": "autorespond remove <trigger>"})
    @commands.has_permissions(manage_guild=True)
    async def phrase_remove(self, ctx, *, trigger: str):
        """Remove a phrase response."""
        trigger = trigger.strip().lower()
        existing = self.phrase_responders.get(ctx.guild.id, {})
        if trigger not in existing:
            return await ctx.send(view=error("No phrase responder with that trigger."))
        await db.execute("DELETE FROM phrase_responders WHERE guild_id=? AND trigger=?", ctx.guild.id, trigger)
        del existing[trigger]
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · Phrase responder `{trigger}` removed."), timeout=None))

    @autorespond.command(name="list", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def phrase_list(self, ctx):
        """List phrase responses."""
        existing = self.phrase_responders.get(ctx.guild.id, {})
        lines = [f"`{trigger}` → {response[:80]}{' *(exact)*' if exact else ''}"
                 for trigger, (response, exact) in existing.items()]
        await ctx.send(view=panel(ui.TextDisplay("### Phrase Responders\n" + ("\n".join(lines)[:3500] or "No phrase responders configured.")), timeout=None))

    # ---------------- autoreact
    @commands.group(name="reactiontrigger", aliases=["rt"], invoke_without_command=True, case_insensitive=True,
                    extras={"perm": "Manage Server"})
    async def reactiontrigger(self, ctx):
        """Manage reactions triggered by phrases."""
        await ctx.invoke(self.bot.get_command("help"), command="reactiontrigger")

    @reactiontrigger.command(name="add", extras={"perm": "Manage Server", "usage": "reactiontrigger add <trigger> <emoji>"})
    @commands.has_permissions(manage_guild=True)
    async def trigger_add(self, ctx, trigger: str, emoji: str):
        """Add an automatic reaction for a phrase."""
        trigger = trigger.lower()
        try:
            await ctx.message.add_reaction(emoji)
        except discord.HTTPException:
            return await ctx.send(view=error("I could not use that emoji."))
        async with self.trigger_lock:
            existing = self.reaction_triggers.setdefault(ctx.guild.id, [])
            full = (trigger, emoji) not in existing and len(existing) >= 50
            if not full and (trigger, emoji) not in existing:
                await db.execute("INSERT OR IGNORE INTO reaction_triggers VALUES (?, ?, ?)", ctx.guild.id, trigger, emoji)
                existing.append((trigger, emoji))
        if full:
            return await ctx.send(view=error("You can have up to 50 reaction triggers."))
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · Reaction trigger `{trigger}` saved."), timeout=None))

    @reactiontrigger.command(name="remove", extras={"perm": "Manage Server", "usage": "reactiontrigger remove <trigger>"})
    @commands.has_permissions(manage_guild=True)
    async def trigger_remove(self, ctx, trigger: str):
        """Remove reactions for a trigger."""
        trigger = trigger.lower()
        async with self.trigger_lock:
            existing = self.reaction_triggers.get(ctx.guild.id, [])
            found = any(item[0] == trigger for item in existing)
            if found:
                await db.execute("DELETE FROM reaction_triggers WHERE guild_id=? AND trigger=?", ctx.guild.id, trigger)
                self.reaction_triggers[ctx.guild.id] = [item for item in existing if item[0] != trigger]
        if not found:
            return await ctx.send(view=error("No reaction trigger with that name."))
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · Reaction trigger `{trigger}` removed."), timeout=None))

    @reactiontrigger.command(name="list", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def trigger_list(self, ctx):
        """List automatic reaction triggers."""
        entries = self.reaction_triggers.get(ctx.guild.id, [])
        text = "\n".join(f"`{trigger}` → {emoji}" for trigger, emoji in entries)
        await ctx.send(view=panel(ui.TextDisplay("### Reaction Triggers\n" + (text[:3500] or "None configured.")), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.group(name="autoreact", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def autoreact(self, ctx):
        """Auto-react to message keywords."""
        await ctx.send(view=AutoReactView(self, ctx), allowed_mentions=discord.AllowedMentions.none())

    @autoreact.command(name="create", aliases=["add"], extras={"perm": "Manage Server", "usage": "autoreact create <keyword> <emoji>"})
    @commands.has_permissions(manage_guild=True)
    async def re_create(self, ctx, keyword: str, emoji: str):
        """Create an autoreact."""
        keyword = keyword.lower()
        try:
            await ctx.message.add_reaction(emoji)  # check ki emoji valid hai
        except discord.HTTPException:
            return await show_usage(ctx)
        async with self.react_lock:
            await db.execute("INSERT OR REPLACE INTO autoreacts VALUES (?, ?, ?)", ctx.guild.id, keyword, emoji)
            self.reacts.setdefault(ctx.guild.id, {})[keyword] = emoji
        safe = discord.utils.escape_mentions(discord.utils.escape_markdown(keyword))
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · autoreact `{safe}` created with {emoji}."), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @autoreact.command(name="remove", extras={"perm": "Manage Server", "usage": "autoreact remove <keyword>"})
    @commands.has_permissions(manage_guild=True)
    async def re_remove(self, ctx, keyword: str):
        """Remove an autoreact."""
        keyword = keyword.lower()
        async with self.react_lock:
            if keyword not in self.reacts.get(ctx.guild.id, {}):
                return await ctx.send(view=error(f"No autoreact named `{keyword}`."))
            await db.execute("DELETE FROM autoreacts WHERE guild_id=? AND keyword=?", ctx.guild.id, keyword)
            self.reacts[ctx.guild.id].pop(keyword, None)
        safe = discord.utils.escape_mentions(discord.utils.escape_markdown(keyword))
        await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · autoreact `{safe}` removed."), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    @autoreact.command(name="list", extras={"perm": "None"})
    async def re_list(self, ctx):
        """List autoreacts."""
        items = self.reacts.get(ctx.guild.id, {})
        body = "\n".join(f"`{n}.` **{discord.utils.escape_markdown(k)}** → {v}" for n, (k, v) in enumerate(items.items(), 1))
        await ctx.send(view=panel(ui.TextDisplay(f"### Autoreacts\n{body[:3500] or 'No autoreacts configured for this server.'}"), timeout=None),
                       allowed_mentions=discord.AllowedMentions.none())

    # ---------------- sticky messages
    @commands.command(name="sticky", extras={"perm": "Manage Messages", "usage": "sticky <message|off>"})
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, send_messages=True, read_message_history=True)
    async def sticky(self, ctx, *, content: str):
        """Keep a message at the bottom of the current channel."""
        channel_id = ctx.channel.id
        lock = self.sticky_locks.setdefault(channel_id, asyncio.Lock())
        async with lock:
            previous = self.stickies.get(channel_id)
            if content.strip().lower() in ("off", "remove"):
                if not previous:
                    return await ctx.send(view=error("No sticky message is set in this channel."))
                if not await self._delete_sticky(ctx.channel, previous[2]):
                    return await ctx.send(view=error("Couldn't remove the existing sticky message."))
                await db.execute("DELETE FROM sticky_messages WHERE channel_id=?", channel_id)
                self.stickies.pop(channel_id, None)
                return await ctx.send(view=panel(ui.TextDisplay(f"{E.TICK} · Sticky message removed."), timeout=None))
            content = content.strip()
            if not content or len(content) > 1900:
                return await show_usage(ctx)
            if previous and not await self._delete_sticky(ctx.channel, previous[2]):
                return await ctx.send(view=error("Couldn't remove the existing sticky message."))
            try:
                sent = await ctx.channel.send(content, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                return await ctx.send(view=error("Couldn't send the sticky message in this channel."))
            await db.execute("INSERT OR REPLACE INTO sticky_messages VALUES (?, ?, ?, ?)", channel_id, ctx.guild.id, content, sent.id)
            self.stickies[channel_id] = (ctx.guild.id, content, sent.id)

    @staticmethod
    async def _delete_sticky(channel, message_id):
        try:
            message = await channel.fetch_message(message_id)
            await message.delete()
        except discord.NotFound:
            return True
        except discord.HTTPException:
            return False
        return True

    async def _refresh_sticky(self, message):
        channel_id = message.channel.id
        config = self.stickies.get(channel_id)
        if not config or config[0] != message.guild.id:
            return
        context = await self.bot.get_context(message)
        if context.command and context.command.qualified_name == "sticky":
            return
        lock = self.sticky_locks.setdefault(channel_id, asyncio.Lock())
        async with lock:
            config = self.stickies.get(channel_id)
            if not config or config[0] != message.guild.id:
                return
            if not await self._delete_sticky(message.channel, config[2]):
                return
            try:
                sent = await message.channel.send(config[1], allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                return
            await db.execute("UPDATE sticky_messages SET message_id=? WHERE channel_id=?", sent.id, channel_id)
            self.stickies[channel_id] = (config[0], config[1], sent.id)

    # ---------------- engine
    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot or not m.content:
            return
        low = m.content.lower().strip()
        resp = self.responders.get(m.guild.id, {}).get(low)
        if resp:
            try:
                await m.channel.send(view=responder_view(resp[0]), delete_after=resp[1] or None, allowed_mentions=discord.AllowedMentions(everyone=False, roles=False))
            except discord.HTTPException:
                pass
        else:
            for trigger, (response, exact) in self.phrase_responders.get(m.guild.id, {}).items():
                matches = low == trigger if exact else trigger in low
                if matches:
                    try:
                        await m.channel.send(view=responder_view(response), allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        pass
                    break
        reacted = set()
        for k, emoji in self.reacts.get(m.guild.id, {}).items():
            if re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low):
                try:
                    await m.add_reaction(emoji)
                    reacted.add(emoji)
                except discord.HTTPException:
                    pass
        for trigger, emoji in self.reaction_triggers.get(m.guild.id, []):
            if trigger in low and emoji not in reacted:
                try:
                    await m.add_reaction(emoji)
                    reacted.add(emoji)
                except discord.HTTPException:
                    pass
        await self._refresh_sticky(m)


async def setup(bot):
    await bot.add_cog(Automation(bot))
