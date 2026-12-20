"""Staff applications, Suggestions aur Feedback."""
import json
import asyncio
import discord
from discord import ui
from discord.ext import commands
from utils import db
from utils import emojis as E
from utils.ui import qembed, sep, error, success, ACCENT, WHITE, spaced
from utils.banners import banner
from utils.components import finish, button, row, panel, header, Owned, TextModal, confirm_view, send_confirm
from utils.checks import premium


# ============================================================ STAFF
class StaffSetup(Owned):
    def __init__(self, ctx, ex):
        super().__init__(ctx)
        ex = ex or {}
        self.questions = ex.get("questions") or []
        self.role = ex.get("role")
        self.review = ex.get("review")
        self.manager = ex.get("manager")

    def page(self):
        role = ui.RoleSelect(placeholder="Accepted Role — given to accepted applicants", default_values=[discord.Object(id=self.role)] if self.role else [])
        review = ui.ChannelSelect(placeholder="Review Channel — where applications are sent", channel_types=[discord.ChannelType.text],
                                  default_values=[discord.Object(id=self.review)] if self.review else [])
        manager = ui.RoleSelect(placeholder="Staff Manager Role — can accept or reject", default_values=[discord.Object(id=self.manager)] if self.manager else [])

        def setter(attr, sel):
            async def cb(i):
                setattr(self, attr, sel.values[0].id)
                await i.response.edit_message(view=self.page())
            return self.guard(cb)
        role.callback, review.callback, manager.callback = setter("role", role), setter("review", review), setter("manager", manager)

        async def add_q(i):
            async def done(mi, vals):
                self.questions = [q.strip() for q in vals[0].split("|") if q.strip()][:20]
                await mi.response.edit_message(view=self.page())
            await i.response.send_modal(TextModal("Set Application Questions", [
                ("Questions — separate each one with |", " | ".join(self.questions), True, True, "How old are you? | Why do you want to be staff? | ...")], done))

        async def save(i):
            if not (self.questions and self.role and self.review):
                return await i.response.send_message("Set questions, an accepted role and a review channel first.", ephemeral=True)
            await db.execute("INSERT OR REPLACE INTO staff_config VALUES (?, 1, ?, ?, ?, ?)", i.guild_id, json.dumps(self.questions), self.role, self.review, self.manager)
            v = ui.LayoutView(timeout=None)
            v.add_item(ui.Container(
                ui.Section(ui.TextDisplay(f"## Staff Applications Saved\n**Questions:** {len(self.questions)} question(s)\n**Accepted Role:** <@&{self.role}>\n"
                                          f"**Review Channel:** <#{self.review}>\n**Staff Manager Role:** " + (f"<@&{self.manager}>" if self.manager else "Not set")),
                           accessory=ui.Thumbnail(media=self.ctx.bot.user.display_avatar.url)),
                sep(), ui.TextDisplay("Run `staff reset` to disable staff applications."), accent_colour=0x57F287))
            await i.response.edit_message(view=v)

        async def cancel(i):
            await finish(i, "Setup cancelled.")

        q = f"{len(self.questions)} set" if self.questions else "Not set"
        fmt = lambda v, k: (f"<@&{v}>" if k == "r" else f"<#{v}>") if v else "Not selected"
        return panel(
            banner('staff'), ui.TextDisplay("> Configure the staff application system for this server."), sep(),
            ui.TextDisplay(f"**Questions:** {q}\n**Accepted Role:** {fmt(self.role, 'r')}\n**Review Channel:** {fmt(self.review, 'c')}\n**Staff Manager Role:** {fmt(self.manager, 'r')}"),
            sep(), row(button("Edit Questions" if self.questions else "Add Questions", self.guard(add_q))), row(role), row(review), row(manager),
            row(button("Save Setup", self.guard(save), discord.ButtonStyle.success), button("Cancel", self.guard(cancel))))


async def staff_cfg(gid):
    r = await db.fetchone("SELECT enabled, questions, role, review, manager FROM staff_config WHERE guild_id=?", gid)
    return {"enabled": bool(r[0]), "questions": json.loads(r[1]), "role": r[2], "review": r[3], "manager": r[4]} if r else None


class ReviewModal(ui.Modal, title="Submit a Review"):
    def __init__(self, cog):
        super().__init__()
        self.cog = cog
        self.rating = ui.TextInput(placeholder="Enter a number from 1 to 5", max_length=1, required=True)
        self.review = ui.TextInput(style=discord.TextStyle.paragraph, placeholder="Tell us about your experience...", max_length=1000, required=True)
        self.shot = ui.FileUpload(required=False, min_values=0, max_values=1)
        self.add_item(ui.Label(text="Rate our service (1-5)", component=self.rating))
        self.add_item(ui.Label(text="Your review", component=self.review))
        self.add_item(ui.Label(text="Screenshot (optional)", description="Upload a file under 20 MB.", component=self.shot))

    async def on_submit(self, i: discord.Interaction):
        if not self.rating.value.strip().isdigit() or not 1 <= int(self.rating.value) <= 5:
            return await i.response.send_message("Rating must be a number from 1 to 5.", ephemeral=True)
        ch = i.guild.get_channel(self.cog.feed.get(i.guild_id, 0))
        if not ch:
            return await i.response.send_message("Feedback is not set up in this server.", ephemeral=True)
        await i.response.defer(ephemeral=True, thinking=True)
        n = int(self.rating.value)
        e = discord.Embed(color=WHITE, description="> " + self.review.value.replace("\n", "\n> "))
        e.set_author(name=f"Feedback by {i.user.name}", icon_url=i.user.display_avatar.url)
        e.set_thumbnail(url=i.user.display_avatar.url)
        e.add_field(name="Rating", value=E.STAR * n, inline=False)
        files = []
        for att in (self.shot.values or [])[:1]:
            if (att.content_type or "").startswith("image/"):
                files.append(await att.to_file())
                e.set_image(url=f"attachment://{files[0].filename}")
        v = ui.View(timeout=None)
        v.add_item(ui.Button(label="Submit a Review", style=discord.ButtonStyle.secondary, custom_id="fb:submit"))
        await ch.send(embed=e, view=v, files=files)
        done = discord.Embed(color=WHITE, description=f"> Your review is live in {ch.mention}\n> -# Thanks for taking the time, it genuinely helps.")
        await i.followup.send(embed=done, ephemeral=True)


# ============================================================ COG
class Community(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.sugg, self.feed = {}, {}  # guild -> channel cache

    async def cog_load(self):
        await db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS staff_config (guild_id INTEGER PRIMARY KEY, enabled INTEGER, questions TEXT, role INTEGER, review INTEGER, manager INTEGER);
        CREATE TABLE IF NOT EXISTS suggestion_config (guild_id INTEGER PRIMARY KEY, channel_id INTEGER);
        CREATE TABLE IF NOT EXISTS suggestion_votes (message_id INTEGER, user_id INTEGER, vote INTEGER, PRIMARY KEY (message_id, user_id));
        CREATE TABLE IF NOT EXISTS feedback_config (guild_id INTEGER PRIMARY KEY, channel_id INTEGER);
        """)
        await db.conn.commit()
        for g, c in await db.fetchall("SELECT guild_id, channel_id FROM suggestion_config"):
            self.sugg[g] = c
        for g, c in await db.fetchall("SELECT guild_id, channel_id FROM feedback_config"):
            self.feed[g] = c

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    # ---------------- staff
    @commands.group(name="staff", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def staff(self, ctx):
        """Customizable staff application forms for members."""
        await ctx.invoke(self.bot.get_command("help"), command="staff")

    @staff.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def staff_setup(self, ctx):
        """Configure the staff application system."""
        await ctx.send(view=StaffSetup(ctx, await staff_cfg(ctx.guild.id)).page())

    async def _staff_toggle(self, ctx, on):
        if not await staff_cfg(ctx.guild.id):
            return await ctx.send(view=panel(ui.TextDisplay("### Not Configured\nRun `staff setup` to configure staff applications."), timeout=None))
        await db.execute("UPDATE staff_config SET enabled=? WHERE guild_id=?", int(on), ctx.guild.id)
        await ctx.send(view=success(f"Staff applications have been **{'enabled' if on else 'disabled'}**."))

    @staff.command(name="enable", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def staff_enable(self, ctx):
        """Open staff applications."""
        await self._staff_toggle(ctx, True)

    @staff.command(name="disable", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def staff_disable(self, ctx):
        """Close staff applications."""
        await self._staff_toggle(ctx, False)

    @staff.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def staff_reset(self, ctx):
        """Reset staff application settings."""
        await db.execute("DELETE FROM staff_config WHERE guild_id=?", ctx.guild.id)
        await ctx.send(embed=qembed("Staff configuration has been reset.", ctx.guild))

    @staff.command(name="apply", extras={"perm": "None"})
    @premium("STAFF_APPLY_PREMIUM")
    async def staff_apply(self, ctx):
        """Apply for staff."""
        c = await staff_cfg(ctx.guild.id)
        if not c or not c["enabled"]:
            return await ctx.send(view=error("Staff applications are closed in this server."))
        review = ctx.guild.get_channel(c["review"])
        if not review:
            return await ctx.send(view=error("The review channel no longer exists."))
        ow = {ctx.guild.default_role: discord.PermissionOverwrite(view_channel=False),
              ctx.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
              ctx.author: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)}
        name = "apply-" + "".join(ch if ch.isalnum() else "-" for ch in ctx.author.name.lower())[:30]
        try:
            ch = await ctx.guild.create_text_channel(name, overwrites=ow, category=review.category, reason="Staff application")
        except discord.HTTPException:
            return await ctx.send(view=error("I couldn't create the application channel (need Manage Channels)."))
        await ctx.send(view=success(f"Your application channel is ready: {ch.mention}"))
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(f"**{ctx.guild.name}**\n## Staff Application\n> This channel is private i.e only you can see it.\n> You have **10 minutes** to respond to each question."),
                                sep(), ui.TextDisplay("-# The channel will be deleted once you're done with it."), accent_colour=ACCENT))
        await ch.send(ctx.author.mention, view=v)
        answers = []
        try:
            for n, q in enumerate(c["questions"], 1):
                qv = ui.LayoutView(timeout=None)
                qv.add_item(ui.Container(ui.TextDisplay(f"**Question {n} of {len(c['questions'])}**\n> {q}"), accent_colour=ACCENT))
                await ch.send(view=qv)
                msg = await self.bot.wait_for("message", timeout=600, check=lambda m: m.author.id == ctx.author.id and m.channel.id == ch.id)
                answers.append((q, msg.content[:900] or "(attachment)"))
        except asyncio.TimeoutError:
            await ch.send(view=error("Time's up — your application was cancelled."))
            await asyncio.sleep(5)
            return await ch.delete()
        body = "\n".join(f"**{q}**\n{a}" for q, a in answers)
        r = ui.ActionRow()
        r.add_item(ui.Button(label="Accept", style=discord.ButtonStyle.success, custom_id=f"staff:acc:{ctx.author.id}"))
        r.add_item(ui.Button(label="Reject", style=discord.ButtonStyle.danger, custom_id=f"staff:rej:{ctx.author.id}"))
        rv = ui.LayoutView(timeout=None)
        rv.add_item(ui.Container(ui.Section(ui.TextDisplay(f"## Staff Application\n**Applicant:** {ctx.author.mention} (`{ctx.author.id}`)"),
                                            accessory=ui.Thumbnail(media=ctx.author.display_avatar.url)),
                                 sep(), ui.TextDisplay(body[:3500]), sep(), r, accent_colour=ACCENT))
        await review.send(view=rv)
        await ch.send(view=success("Your application has been submitted! This channel will be deleted shortly."))
        await asyncio.sleep(6)
        try:
            await ch.delete()
        except discord.HTTPException:
            pass

    # ---------------- suggestions & feedback setup (same flow)
    async def _channel_setup(self, ctx, kind, title, desc, table, cache):
        s = Owned(ctx)
        sel = ui.ChannelSelect(placeholder="Select a text channel...", channel_types=[discord.ChannelType.text])

        async def pick(i):
            ch = i.guild.get_channel(sel.values[0].id)
            await db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?, ?)", i.guild_id, ch.id)
            cache[i.guild_id] = ch.id
            await finish(i, f"{kind.title()} setup completed successfully.")
            try:
                if kind == "feedback":
                    r = ui.ActionRow()
                    r.add_item(ui.Button(label="Submit a Review", style=discord.ButtonStyle.secondary, custom_id="fb:submit"))
                    v = ui.LayoutView(timeout=None)
                    v.add_item(ui.Container(ui.TextDisplay(f"{E.FEEDBACK} Share your experience with our services.\nYour feedback helps us grow."), r))
                    await ch.send(view=v)
                else:
                    await ch.send(view=panel(ui.TextDisplay(f"## {E.CATEGORY['Suggestions']} Suggestions\n> Have an idea? Type it in this channel and others can vote on it."), timeout=None))
            except discord.HTTPException:
                pass
        sel.callback = s.guard(pick)
        await ctx.send(view=panel(banner("suggestion" if kind == "suggestions" else kind), ui.TextDisplay(f"> {desc}"), sep(), row(sel)))

    async def _channel_reset(self, ctx, kind, table, cache):
        async def yes(i):
            await db.execute(f"DELETE FROM {table} WHERE guild_id=?", i.guild_id)
            cache.pop(i.guild_id, None)
            await finish(i, f"{kind.title()} configuration has been reset.", ctx.guild)
        await send_confirm(ctx, "Do you really want to proceed with the reset?", "Confirm Reset", yes)

    @commands.group(name="suggestions", aliases=["suggestion"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def suggestions(self, ctx):
        """Let members submit and vote on ideas."""
        await ctx.invoke(self.bot.get_command("help"), command="suggestions")

    @suggestions.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def sugg_setup(self, ctx):
        """Set the suggestions channel."""
        await self._channel_setup(ctx, "suggestions", "SUGGESTION", "Configure the suggestions channel for this server.", "suggestion_config", self.sugg)

    @suggestions.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def sugg_reset(self, ctx):
        """Reset suggestions."""
        await self._channel_reset(ctx, "suggestions", "suggestion_config", self.sugg)

    @commands.group(name="feedback", invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def feedback(self, ctx):
        """Let members leave reviews via a dedicated channel."""
        await ctx.invoke(self.bot.get_command("help"), command="feedback")

    @feedback.command(name="setup", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def feed_setup(self, ctx):
        """Set the feedback channel."""
        await self._channel_setup(ctx, "feedback", "FEEDBACK", "Configure the feedback channel for this server.", "feedback_config", self.feed)

    @feedback.command(name="reset", extras={"perm": "Manage Server"})
    @commands.has_permissions(manage_guild=True)
    async def feed_reset(self, ctx):
        """Reset feedback."""
        await self._channel_reset(ctx, "feedback", "feedback_config", self.feed)

    # ---------------- message handling
    @staticmethod
    def vote_view(up, down):
        v = ui.View(timeout=None)
        v.add_item(ui.Button(label=f"Support ({up})", style=discord.ButtonStyle.secondary, custom_id="sugg:up"))
        v.add_item(ui.Button(label=f"Oppose ({down})", style=discord.ButtonStyle.secondary, custom_id="sugg:down"))
        return v

    @commands.Cog.listener()
    async def on_message(self, m: discord.Message):
        if not m.guild or m.author.bot or not m.content:
            return
        if self.sugg.get(m.guild.id) == m.channel.id:
            try:
                await m.delete()
            except discord.HTTPException:
                pass
            e = discord.Embed(color=WHITE, description="> " + m.content[:3800].replace("\n", "\n> "))
            e.set_author(name=f"Suggested by {m.author.name}", icon_url=m.author.display_avatar.url)
            e.set_thumbnail(url=m.author.display_avatar.url)
            e.add_field(name="Cast Your Vote Below!", value="\u200b", inline=False)
            msg = await m.channel.send(embed=e, view=self.vote_view(0, 0))
            try:
                await msg.create_thread(name=f"{m.author.name} - Suggestion"[:100])
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_interaction(self, i: discord.Interaction):
        if i.type != discord.InteractionType.component:
            return
        cid = (i.data or {}).get("custom_id", "")
        if cid == "fb:submit":
            try:
                return await i.response.send_modal(ReviewModal(self))
            except Exception as ex:
                import logging
                logging.getLogger("liability.feedback").exception("review modal failed")
                if not i.response.is_done():
                    return await i.response.send_message(f"Could not open the review form: `{ex}`", ephemeral=True)
                return
        if cid in ("sugg:up", "sugg:down"):
            vote = 1 if cid == "sugg:up" else -1
            prev = await db.fetchone("SELECT vote FROM suggestion_votes WHERE message_id=? AND user_id=?", i.message.id, i.user.id)
            if prev and prev[0] == vote:
                await db.execute("DELETE FROM suggestion_votes WHERE message_id=? AND user_id=?", i.message.id, i.user.id)
            else:
                await db.execute("INSERT OR REPLACE INTO suggestion_votes VALUES (?, ?, ?)", i.message.id, i.user.id, vote)
            up = (await db.fetchone("SELECT COUNT(*) FROM suggestion_votes WHERE message_id=? AND vote=1", i.message.id))[0]
            down = (await db.fetchone("SELECT COUNT(*) FROM suggestion_votes WHERE message_id=? AND vote=-1", i.message.id))[0]
            await i.response.edit_message(view=self.vote_view(up, down))
        elif cid.startswith("staff:"):
            _, act, uid = cid.split(":")
            c = await staff_cfg(i.guild_id)
            if not c:
                return await i.response.send_message("Staff applications are not configured.", ephemeral=True)
            mgr = i.guild.get_role(c["manager"]) if c["manager"] else None
            if not (i.user.guild_permissions.manage_guild or (mgr and mgr in i.user.roles)):
                return await i.response.send_message("Only staff managers can review applications.", ephemeral=True)
            member = i.guild.get_member(int(uid))
            accepted = act == "acc"
            if accepted and member and (role := i.guild.get_role(c["role"])):
                try:
                    await member.add_roles(role, reason=f"Staff application accepted by {i.user}")
                except discord.HTTPException:
                    pass
            if member:
                e = discord.Embed(color=WHITE, title="Staff Application Accepted" if accepted else "Staff Application Rejected",
                                  description=(f"> Congratulations! Your staff application in **{i.guild.name}** has been accepted!" if accepted
                                               else f"> Unfortunately, your staff application in **{i.guild.name}** has been rejected."))
                e.set_author(name=i.guild.name, icon_url=i.guild.icon.url if i.guild.icon else None)
                try:
                    await member.send(embed=e)
                except discord.HTTPException:
                    pass
            v = ui.LayoutView(timeout=None)
            v.add_item(ui.Container(ui.TextDisplay(f"## Staff Application\n**Applicant:** <@{uid}>\n**Status:** "
                                                   f"{E.TICK + ' Accepted' if accepted else E.CROSS + ' Rejected'} by {i.user.mention}"), accent_colour=ACCENT))
            await i.response.edit_message(view=v)


async def setup(bot):
    await bot.add_cog(Community(bot))
