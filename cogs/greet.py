import json
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils.ui import qembed, sep, success, error, box
from utils.components import finish, button, row, panel, Owned, TextModal
from utils.variables import VARIABLES, fill
from cogs.tickets import blocks_to_items

LABEL = {"greet": "Welcomer", "farewell": "Farewell"}
DEFAULT_VAR_HINT = {
    "greet": "{user.mention}, {guild.name}, and\n{guild.count}",
    "farewell": "{user.name}, {guild.name}, and\n{guild.count}",
}
DELETE_AFTER = [("Never", 0), ("5 seconds", 5), ("10 seconds", 10), ("30 seconds", 30), ("1 minute", 60), ("5 minutes", 300)]
FIELD_META = {
    "title": ("Title", "Set the embed title"), "description": ("Description", "Set the embed description"),
    "author": ("Author", "Set the embed author name, link, and icon"), "footer": ("Footer", "Set the footer text and icon"),
    "color": ("Color", "Set the embed colour (blank to remove)"), "thumbnail": ("Thumbnail", "Set the thumbnail image URL"),
    "image": ("Image", "Set the main image URL"), "content": ("Message Content", "Text shown above the embed (supports variables)"),
    "links": ("Link Buttons", "Add link buttons below the embed"),
}
ACCENTS = {"Default (none)": None, "Red": "ED4245", "Orange": "F57C00", "Yellow": "FEE75C", "Green": "57F287", "Blue": "5865F2", "Purple": "9B59B6", "Pink": "EB459E", "White": "FFFFFF"}


# ---------------------------------------------------------------- render
def _hex(v, default=0xFFFFFF):
    try:
        return int(str(v).lstrip("#"), 16)
    except (TypeError, ValueError):
        return default


def render(cfg: dict, member: discord.Member) -> dict:
    """Saved config ko channel.send() ke kwargs mein badalta hai."""
    style = cfg.get("style")
    if style == "normal":
        return {"content": fill(cfg.get("message"), member) or "\u200b"}
    if style == "embed":
        d = cfg.get("embed", {})
        e = discord.Embed(title=fill(d.get("title"), member), description=fill(d.get("description"), member), color=_hex(d.get("color")))
        if d.get("author_name") or d.get("author"):
            e.set_author(name=fill(d.get("author_name") or d.get("author"), member), url=d.get("author_url") or None,
                         icon_url=fill(d.get("author_icon"), member) or None)
        if d.get("thumbnail"):
            e.set_thumbnail(url=fill(d["thumbnail"], member))
        if d.get("image"):
            e.set_image(url=fill(d["image"], member))
        if d.get("footer_text") or d.get("footer"):
            e.set_footer(text=fill(d.get("footer_text") or d.get("footer"), member), icon_url=fill(d.get("footer_icon"), member) or None)
        out = {"content": fill(d.get("content"), member) or None, "embed": e}
        if d.get("links"):
            v = ui.View(timeout=None)
            for label, url in d["links"][:5]:
                v.add_item(ui.Button(label=label[:80], url=url, style=discord.ButtonStyle.link))
            out["view"] = v
        return out
    v = ui.LayoutView(timeout=None)
    v.add_item(ui.Container(*build_components(cfg.get("components", []), member), accent_colour=_hex(cfg.get("accent"), None) if cfg.get("accent") else None))
    return {"view": v}


def build_components(items, member=None):
    filled = []
    for c in items:
        c = dict(c)
        if member:
            for k in ("content", "url"):
                if isinstance(c.get(k), str):
                    c[k] = fill(c[k], member)
            if "urls" in c:
                c["urls"] = [fill(u, member) for u in c["urls"]]
        filled.append(c)
    return blocks_to_items(filled)


async def get_cfg(guild_id, kind):
    row_ = await db.fetchone("SELECT channel_id, data, delete_after FROM greetings WHERE guild_id=? AND kind=?", guild_id, kind)
    if not row_:
        return None
    cfg = json.loads(row_[1])
    cfg["channel_id"], cfg["delete_after"] = row_[0], row_[2]
    return cfg


# ---------------------------------------------------------------- setup session
from utils.banners import banner


class GreetSetup(Owned):
    def __init__(self, ctx, kind, existing=None):
        super().__init__(ctx)
        self.kind = kind
        self.label = LABEL[kind]
        ex = existing or {}
        self.channel_id = ex.get("channel_id")
        self.message = ex.get("message")
        self.embed = ex.get("embed", {})
        self.components = ex.get("components", [])
        self.accent = ex.get("accent")
        self.sel = 0
        self.delete_after = ex.get("delete_after", 0)

    # ---------- shared bits
    @property
    def channel_text(self):
        return f"<#{self.channel_id}>" if self.channel_id else "Not set"

    def delete_after_row(self):
        if self.kind != "farewell":
            return None
        sel = ui.Select(placeholder="Delete after...", options=[
            discord.SelectOption(label=l, value=str(v), default=(v == self.delete_after)) for l, v in DELETE_AFTER])

        async def cb(i):
            self.delete_after = int(sel.values[0])
            await i.response.edit_message(view=self.current())
        sel.callback = self.guard(cb)
        return row(sel)

    def delete_after_text(self):
        if self.kind != "farewell":
            return ""
        name = {v: l for l, v in DELETE_AFTER}.get(self.delete_after, f"{self.delete_after}s")
        return f"\nDelete After: {name}"

    async def save(self, i, style):
        data = {"style": style, "message": self.message, "embed": self.embed, "components": self.components, "accent": self.accent}
        await db.execute("INSERT OR REPLACE INTO greetings (guild_id, kind, channel_id, data, delete_after) VALUES (?, ?, ?, ?, ?)",
                         i.guild_id, self.kind, self.channel_id, json.dumps(data), self.delete_after)
        await finish(i, f"{self.label} setup completed successfully.")

    async def cancel(self, i):
        await finish(i, "Setup cancelled.")

    async def variables(self, i):
        await i.response.send_message(view=variables_view(), ephemeral=True)

    # ---------- page 1: channel + style
    def start(self):
        self.current = self.start
        sel = ui.ChannelSelect(placeholder="Search for a channel...", channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                               default_values=[discord.Object(id=self.channel_id)] if self.channel_id else [])

        async def pick(i):
            self.channel_id = sel.values[0].id
            await i.response.edit_message(view=self.start())
        sel.callback = self.guard(pick)

        def go(page):
            async def cb(i):
                if not self.channel_id:
                    return await i.response.send_message(
                        "Please select a welcome channel first using the channel picker below.", ephemeral=True)
                await i.response.edit_message(view=page())
            return self.guard(cb)

        return panel(
            banner(self.kind),
            ui.TextDisplay("> Pick a channel below, then choose a message style."),
            sep(), row(sel), sep(),
            row(button("Normal Message", go(self.normal_page)), button("Embed", go(self.embed_page)),
                button("Container", go(self.container_page)), button("Cancel", self.guard(self.cancel))),
        )

    # ---------- normal message
    def normal_page(self):
        self.current = self.normal_page

        async def edit(i):
            async def done(mi, vals):
                self.message = vals[0]
                await mi.response.edit_message(view=self.normal_page())
            await i.response.send_modal(TextModal("Edit Message", [("Message", self.message, True, True)], done))

        async def save_cb(i):
            if not self.message:
                return await i.response.send_message("Set a message first using **Edit Message**.", ephemeral=True)
            await self.save(i, "normal")

        msg = ("> " + self.message.replace("\n", "\n> ")) if self.message else "> No message set yet. Click Edit Message to begin."
        return panel(
            ui.TextDisplay(f"## Normal Message — {self.label}"), sep(),
            ui.TextDisplay(f"**Channel:** {self.channel_text}{self.delete_after_text()}\n\n**Message:**\n{msg}"), sep(),
            ui.TextDisplay("-# Use brace-style variables such as `{user.mention}`, `{guild.name}`, and `{guild.count}` in your message."),
            self.delete_after_row(),
            row(button("Edit Message", self.guard(edit), discord.ButtonStyle.primary), button("Variables", self.guard(self.variables))),
            row(button("Save & Finish", self.guard(save_cb), discord.ButtonStyle.success), button("Cancel", self.guard(self.cancel), discord.ButtonStyle.danger)),
        )

    # ---------- embed editor
    def embed_page(self):
        self.current = self.embed_page
        d = self.embed
        isset = lambda f: bool(d.get(f) or (f == "author" and d.get("author_name")) or (f == "footer" and d.get("footer_text")) or
                               (f == "content" and d.get("content")) or (f == "links" and d.get("links")))
        sel = ui.Select(placeholder="Select a field to edit", options=[
            discord.SelectOption(label=meta[0] + (" ✓" if isset(f) else ""), value=f, description=meta[1]) for f, meta in FIELD_META.items()])

        async def pick(i):
            f = sel.values[0]
            T = lambda title, fields: i.response.send_modal(TextModal(title, fields, done))

            async def done(mi, vals):
                if f in ("title", "description", "thumbnail", "image", "content", "color"):
                    d[f] = vals[0].strip().lstrip("#") if f == "color" else (vals[0] or None)
                elif f == "author":
                    d["author_name"], d["author_url"], d["author_icon"] = (v or None for v in vals)
                elif f == "footer":
                    d["footer_text"], d["footer_icon"] = (v or None for v in vals)
                elif f == "links":
                    d["links"] = [(l.split("|", 1)[0].strip(), l.split("|", 1)[1].strip()) for l in vals[0].splitlines()
                                  if "|" in l and l.split("|", 1)[1].strip().startswith("http")][:5]
                await mi.response.edit_message(view=self.embed_page())
            if f == "title":
                await T("Set Embed Title", [("Title text", d.get("title"), False, False)])
            elif f == "description":
                await T("Set Embed Description", [("Description", d.get("description"), True, False)])
            elif f == "author":
                await T("Set Embed Author", [("Author name", d.get("author_name"), False, False), ("Author URL (optional)", d.get("author_url"), False, False),
                                             ("Author icon URL", d.get("author_icon"), False, False, "https://example.com/icon.png or {user.avatar}")])
            elif f == "footer":
                await T("Set Embed Footer", [("Footer text", d.get("footer_text"), False, False, "Thanks for being part of {guild.name}!"),
                                             ("Footer icon URL", d.get("footer_icon"), False, False, "https://example.com/icon.png or {user.avatar}")])
            elif f == "color":
                await T("Set Embed Color", [("Hex colour (blank to remove)", d.get("color"), False, False, "5865F2")])
            elif f == "thumbnail":
                await T("Set Thumbnail URL", [("Thumbnail URL (leave blank to remove)", d.get("thumbnail"), False, False, "https://example.com/image.png")])
            elif f == "image":
                await T("Set Image URL", [("Image URL (leave blank to remove)", d.get("image"), False, False, "https://example.com/image.png")])
            elif f == "content":
                await T("Set Message Content", [("Message content (supports variables)", d.get("content"), True, False, "Welcome {user.mention}!")])
            else:
                await T("Set Link Buttons", [("Buttons — one per line: Label | URL (max 5)", "\n".join(f"{a} | {b}" for a, b in d.get("links", [])), True, False)])
        sel.callback = self.guard(pick)

        async def save_cb(i):
            if not any(d.get(f) for f in ("title", "description", "image", "content")):
                return await i.response.send_message("Add at least a title, description or image first.", ephemeral=True)
            await self.save(i, "embed")

        return panel(
            ui.TextDisplay(f"## Embed Editor\n**Channel:** {self.channel_text}{self.delete_after_text()}\n"
                           "**Variables:** `{user.mention}` `{guild.name}` `{guild.count}` `{user.avatar}`"),
            sep(), row(sel), self.delete_after_row(),
            row(button("Save & Finish", self.guard(save_cb), discord.ButtonStyle.success), button("Variables", self.guard(self.variables)),
                button("Cancel", self.guard(self.cancel), discord.ButtonStyle.danger)),
        )

    # ---------- container builder
    def container_page(self):
        self.current = self.container_page
        names = {"text": "Text Display", "thumb": "Section with Thumbnail", "sep": "Separator", "image": "Image", "gallery": "Media Gallery", "links": "Link Buttons Row"}
        self.sel = min(self.sel, max(len(self.components) - 1, 0))
        parts = [ui.TextDisplay("Empty container. Use the controls below to add components.")] if not self.components else build_components(self.components)
        add = ui.Select(placeholder="Add a new component...", options=[
            discord.SelectOption(label="Text Display", value="text", description="A block of formatted text (markdown supported)."),
            discord.SelectOption(label="Section with Thumbnail", value="thumb", description="Text content with a thumbnail image accessory."),
            discord.SelectOption(label="Separator", value="sep", description="A spacer line, optionally with a divider."),
            discord.SelectOption(label="Media Gallery", value="gallery", description="Up to 10 image/video URLs in a gallery."),
            discord.SelectOption(label="Link Buttons Row", value="links", description="Up to 5 link buttons in a row.")])

        async def add_cb(i):
            k = add.values[0]
            if k == "sep":
                self.components.append({"type": "sep"})
                self.sel = len(self.components) - 1
                return await i.response.edit_message(view=self.container_page())

            async def done(mi, vals):
                if k == "text":
                    blk = {"type": "text", "content": vals[0]}
                elif k == "thumb":
                    blk = {"type": "thumb", "content": vals[0], "url": vals[1]}
                elif k == "gallery":
                    blk = {"type": "gallery", "urls": [u.strip() for u in vals[0].splitlines() if u.strip()][:10]}
                else:
                    blk = {"type": "links", "items": [(l.split("|", 1)[0].strip(), l.split("|", 1)[1].strip()) for l in vals[0].splitlines()
                                                      if "|" in l and l.split("|", 1)[1].strip().startswith("http")][:5]}
                if k == "links" and not blk["items"]:
                    return await mi.response.send_message("Use `Label | https://link` on each line.", ephemeral=True)
                self.components.append(blk)
                self.sel = len(self.components) - 1
                await mi.response.edit_message(view=self.container_page())
            fields = {"text": [("Content (markdown supported)", None, True, True)],
                      "thumb": [("Text content", None, True, True), ("Thumbnail image URL", None, False, True)],
                      "gallery": [("Image/video URLs (one per line, max 10)", None, True, True)],
                      "links": [("Buttons — one per line: Label | URL (max 5)", None, True, True)]}[k]
            await i.response.send_modal(TextModal(f"Add {names[k]}"[:45], fields, done))
        add.callback = self.guard(add_cb)
        rows = []
        if self.components:
            pick = ui.Select(placeholder="Select a component to manage...", options=[
                discord.SelectOption(label=f"{n + 1}. {names[c['type']]}", value=str(n), default=n == self.sel) for n, c in enumerate(self.components[:25])])

            async def pick_cb(i):
                self.sel = int(pick.values[0])
                await i.response.edit_message(view=self.container_page())
            pick.callback = self.guard(pick_cb)

            async def edit(i):
                b = self.components[self.sel]
                if b["type"] not in ("text", "thumb", "image"):
                    return await i.response.send_message("Remove this component and add it again to change it.", ephemeral=True)

                async def done(mi, vals):
                    b["url" if b["type"] == "image" else "content"] = vals[0]
                    if b["type"] == "thumb":
                        b["url"] = vals[1]
                    await mi.response.edit_message(view=self.container_page())
                fields = [("Image URL", b.get("url"), False, True)] if b["type"] == "image" else [("Content (markdown supported)", b["content"], True, True)] + \
                         ([("Thumbnail image URL", b.get("url"), False, True)] if b["type"] == "thumb" else [])
                await i.response.send_modal(TextModal("Edit Component", fields, done))

            def mover(dlt):
                async def cb(i):
                    j = self.sel + dlt
                    if 0 <= j < len(self.components):
                        self.components[self.sel], self.components[j] = self.components[j], self.components[self.sel]
                        self.sel = j
                    await i.response.edit_message(view=self.container_page())
                return self.guard(cb)

            async def remove(i):
                self.components.pop(self.sel)
                await i.response.edit_message(view=self.container_page())
            rows = [row(pick), row(button("Edit", self.guard(edit)), button("Move Up", mover(-1)), button("Move Down", mover(1)),
                                   button("Remove", self.guard(remove), discord.ButtonStyle.danger))]

        async def accent(i):
            await i.response.edit_message(view=self.accent_page())

        async def save_cb(i):
            if not self.components:
                return await i.response.send_message("Add at least one component first.", ephemeral=True)
            await self.save(i, "container")
        return panel(
            ui.TextDisplay(f"## {self.label} — Container Builder\n**Channel:** {self.channel_text}{self.delete_after_text()}\n**Accent Color:** {('#' + self.accent) if self.accent else 'none'}\n**Blocks:** {len(self.components)}"),
            sep(), *parts, sep(), *rows, row(add), self.delete_after_row(),
            row(button("Accent Color", self.guard(accent)), button("Save & Finish", self.guard(save_cb), discord.ButtonStyle.success),
                button("Variables", self.guard(self.variables)), button("Cancel", self.guard(self.cancel), discord.ButtonStyle.danger)),
        )

    def accent_page(self):
        sel = ui.Select(placeholder="Choose color option", options=[discord.SelectOption(label=n, value=n) for n in ACCENTS] +
                        [discord.SelectOption(label="Custom hex...", value="__custom")])

        async def pick(i):
            v = sel.values[0]
            if v == "__custom":
                async def done(mi, vals):
                    self.accent = vals[0].strip().lstrip("#") or None
                    await mi.response.edit_message(view=self.container_page())
                return await i.response.send_modal(TextModal("Accent Color", [("Hex colour (blank = none)", self.accent, False, False, "5865F2")], done))
            self.accent = ACCENTS[v]
            await i.response.edit_message(view=self.container_page())
        sel.callback = self.guard(pick)

        async def back(i):
            await i.response.edit_message(view=self.container_page())
        return panel(ui.TextDisplay("**Set Accent Color**\nChoose an option:"), row(sel), row(button("Back", self.guard(back), discord.ButtonStyle.danger)))


def variables_view():
    body = "\n".join(f"`{k}` — {v}" for k, v in VARIABLES.items())
    return box(ui.TextDisplay(f"### Variables\n{body}"))


# ---------------------------------------------------------------- cog
class Greet(commands.Cog, name="Greet & Farewell"):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.execute("CREATE TABLE IF NOT EXISTS greetings (guild_id INTEGER, kind TEXT, channel_id INTEGER, "
                         "data TEXT, delete_after INTEGER DEFAULT 0, PRIMARY KEY (guild_id, kind))")

    async def _setup(self, ctx, kind):
        s = GreetSetup(ctx, kind, await get_cfg(ctx.guild.id, kind))
        await ctx.send(view=s.start())

    async def _test(self, ctx, kind):
        cfg = await get_cfg(ctx.guild.id, kind)
        if not cfg:
            return await ctx.send(view=error(f"{LABEL[kind]} is not configured. Run `{kind} setup` first."))
        ch = ctx.guild.get_channel(cfg["channel_id"])
        if not ch:
            return await ctx.send(view=error("The configured channel no longer exists."))
        await self.send(ch, cfg, ctx.author)
        await ctx.send(view=success(f"sent to {ch.mention}"))

    async def _reset(self, ctx, kind):
        await db.execute("DELETE FROM greetings WHERE guild_id=? AND kind=?", ctx.guild.id, kind)
        await ctx.send(embed=qembed(f"{LABEL[kind]} configuration has been reset.", ctx.guild))

    async def send(self, channel, cfg, member):
        try:
            kwargs = render(cfg, member)
            if "content" in kwargs:
                kwargs["allowed_mentions"] = discord.AllowedMentions(users=True, roles=False, everyone=False)
            if cfg.get("delete_after"):
                kwargs["delete_after"] = cfg["delete_after"]
            await channel.send(**kwargs)
        except discord.HTTPException as e:
            print(f"[greet] send failed in {channel.guild.id}: {e}")

    # ---- greet
    @commands.group(name="greet", aliases=["welcome", "welcomer"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def greet(self, ctx):
        """Welcome new members when they join."""
        await ctx.invoke(self.bot.get_command("help"), command="greet")

    @greet.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def greet_setup(self, ctx):
        """Set up the welcome message (normal, embed or container)."""
        await self._setup(ctx, "greet")

    @greet.command(name="test", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def greet_test(self, ctx):
        """Send a test welcome message."""
        await self._test(ctx, "greet")

    @greet.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def greet_reset(self, ctx):
        """Reset the welcome configuration."""
        await self._reset(ctx, "greet")

    @greet.command(name="off", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def greet_off(self, ctx):
        """Disable the welcome message."""
        await self._reset(ctx, "greet")

    # ---- farewell
    @commands.group(name="farewell", aliases=["goodbye"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def farewell(self, ctx):
        """Send a message when members leave."""
        await ctx.invoke(self.bot.get_command("help"), command="farewell")

    @farewell.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def farewell_setup(self, ctx):
        """Set up the farewell message."""
        await self._setup(ctx, "farewell")

    @farewell.command(name="test", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def farewell_test(self, ctx):
        """Send a test farewell message."""
        await self._test(ctx, "farewell")

    @farewell.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def farewell_reset(self, ctx):
        """Reset the farewell configuration."""
        await self._reset(ctx, "farewell")

    @farewell.command(name="off", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def farewell_off(self, ctx):
        """Disable the farewell message."""
        await self._reset(ctx, "farewell")

    @commands.command(name="variables", extras={"perm": "None"})
    async def variables(self, ctx):
        """Show variables you can use in greet and farewell messages."""
        await ctx.send(view=variables_view())

    # ---- events
    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self._event(member, "greet")

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self._event(member, "farewell")

    async def _event(self, member, kind):
        cfg = await get_cfg(member.guild.id, kind)
        ch = cfg and member.guild.get_channel(cfg["channel_id"])
        if ch:
            await self.send(ch, cfg, member)


async def setup(bot):
    await bot.add_cog(Greet(bot))
