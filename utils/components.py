"""Interactive V2 builders ke liye chhote helpers."""
import discord
from discord import ui
from utils.ui import sep, ACCENT, qembed


def button(label, cb, style=discord.ButtonStyle.secondary, emoji=None, disabled=False):
    b = ui.Button(label=label, style=style, emoji=emoji, disabled=disabled)
    b.callback = cb
    return b


def row(*items):
    r = ui.ActionRow()
    for i in items:
        r.add_item(i)
    return r


def header(guild: discord.Guild, text: str) -> ui.Section | ui.TextDisplay:
    """Header with the server name and icon."""
    if guild.icon:
        return ui.Section(ui.TextDisplay(f"**{guild.name}**\n{text}"), accessory=ui.Thumbnail(media=guild.icon.url))
    return ui.TextDisplay(f"**{guild.name}**\n{text}")


def panel(*children, timeout=300) -> ui.LayoutView:
    v = ui.LayoutView(timeout=timeout)
    v.add_item(ui.Container(*[c for c in children if c is not None], accent_colour=ACCENT))
    return v


class Owned:
    """Base for setup sessions: sirf command chalane wala hi buttons use kare."""
    def __init__(self, ctx):
        self.ctx = ctx
        self.author_id = ctx.author.id

    def guard(self, fn):
        async def wrapped(interaction: discord.Interaction):
            if interaction.user.id != self.author_id:
                return await interaction.response.send_message("This menu isn't for you.", ephemeral=True)
            await fn(interaction)
        return wrapped


class _PanelContext:
    def __init__(self, original, interaction):
        self.original, self.interaction = original, interaction
        self.author = interaction.user

    def __getattr__(self, name):
        return getattr(self.original, name)

    async def send(self, *args, **kwargs):
        kwargs['ephemeral'] = True
        return await self.interaction.followup.send(*args, **kwargs)


class AdminPanel(Owned):
    """Run existing administrator actions from an owned interactive panel."""
    def __init__(self, ctx):
        super().__init__(ctx)
        self.guild_id = ctx.guild.id

    async def allowed(self, interaction):
        if (interaction.user.id != self.author_id or interaction.guild_id != self.guild_id or
                not interaction.user.guild_permissions.administrator):
            await interaction.response.send_message('This panel belongs to its administrator.', ephemeral=True)
            return False
        return True

    async def run(self, interaction, callback, *args, **kwargs):
        if not await self.allowed(interaction):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        await callback(_PanelContext(self.ctx, interaction), *args, **kwargs)
        if interaction.message:
            await interaction.message.edit(view=await self.view())


async def finish(i: discord.Interaction, text: str, guild=None):
    """Setup/reset ke baad UI hata ke original jaisa quote-embed bhejta hai ("X setup completed successfully.")."""
    await i.response.defer()
    try:
        await i.message.delete()
    except discord.HTTPException:
        pass
    await i.channel.send(embed=qembed(text, guild))


def confirm_view(ctx, question: str, confirm_label: str, on_confirm, on_cancel_text="Reset cancelled.", *, timeout=60):
    s = Owned(ctx)

    async def yes(i):
        await on_confirm(i)

    async def no(i):
        await finish(i, on_cancel_text)

    return panel(
        ui.TextDisplay(question),
        sep(),
        row(button(confirm_label, s.guard(yes), discord.ButtonStyle.danger),
            button("Cancel", s.guard(no))),
        timeout=timeout,
    )


class _ConfirmView(ui.View):
    def __init__(self):
        super().__init__(timeout=60)
        self.message = None

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


async def send_confirm(ctx, question: str, confirm_label: str, on_confirm, cancel_text="Reset cancelled."):
    """Confirm view: white-stripe quote embed + 2 grey buttons (Confirm / Cancel).
    Confirm par on_confirm(interaction) chalta hai, Cancel par message hat ke cancel_text aata hai."""
    s = Owned(ctx)
    v = _ConfirmView()
    yes = ui.Button(label=confirm_label, style=discord.ButtonStyle.secondary)
    no = ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)

    async def cancel(i):
        if getattr(getattr(i.message, 'flags', None), 'ephemeral', False):
            await i.response.edit_message(embed=qembed(cancel_text, ctx.guild), view=None)
        else:
            await finish(i, cancel_text, ctx.guild)

    yes.callback, no.callback = s.guard(on_confirm), s.guard(cancel)
    v.add_item(yes)
    v.add_item(no)
    v.message = await ctx.send(embed=qembed(question), view=v)
    return v.message


class TextModal(ui.Modal):
    """Ek ya zyada text inputs wala modal; submit par callback(interaction, values).
    field = (label, default, long, required[, placeholder[, max_length]])"""
    def __init__(self, title, fields, on_submit):
        super().__init__(title=title[:45])
        self._cb = on_submit
        self.inputs = []
        for f in fields:
            label, default, long, required = f[:4]
            ph = f[4] if len(f) > 4 else None
            ml = f[5] if len(f) > 5 else (4000 if long else 256)
            t = ui.TextInput(label=label[:45], default=(default or None), required=required, placeholder=ph,
                             style=discord.TextStyle.paragraph if long else discord.TextStyle.short, max_length=ml)
            self.inputs.append(t)
            self.add_item(t)

    async def on_submit(self, interaction):
        await self._cb(interaction, [t.value for t in self.inputs])
