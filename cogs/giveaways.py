import random
import time
import discord
from discord import ui
from discord.ext import commands, tasks
from cogs.help import show_usage
from utils import db, timeparse
from utils import emojis as E
from utils.ui import box, error, success, ACCENT

GIFT = "🎉"


def gw_view(prize, end, winners, host, ended=False, won=None):
    lines = [f"## {prize}", f"{GIFT} react with {GIFT} to join!" if not ended else "Giveaway has ended!",
             f"⏰ ends: <t:{end}:R>" if not ended else f"⏰ ended: <t:{end}:R>",
             f"👤 hosted by: <@{host}>", f"🏆 picking: {winners} winner{'s' if winners > 1 else ''}!" if not ended else
             f"🏆 winner{'s' if winners > 1 else ''}: {', '.join(f'<@{w}>' for w in won) if won else 'No valid entries'}"]
    v = ui.LayoutView(timeout=None)
    v.add_item(ui.Container(ui.TextDisplay("\n".join(lines)), accent_colour=ACCENT))
    return v


class Giveaways(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.execute("CREATE TABLE IF NOT EXISTS giveaways (message_id INTEGER PRIMARY KEY, guild_id INTEGER, channel_id INTEGER, prize TEXT, "
                         "winners INTEGER, end INTEGER, host INTEGER, ended INTEGER DEFAULT 0)")
        self.loop.start()

    async def cog_unload(self):
        self.loop.cancel()

    async def cog_check(self, ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        return True

    @commands.group(name="giveaway", aliases=["g", "gw"], invoke_without_command=True, extras={"perm": "Manage Server"}, case_insensitive=True)
    async def giveaway(self, ctx):
        """Create and manage Discord giveaways."""
        await ctx.invoke(self.bot.get_command("help"), command="giveaway")

    @giveaway.command(name='list')
    async def g_list(self, ctx):
        """List active giveaways in this server."""
        rows = await db.fetchall('SELECT prize,end,channel_id,message_id FROM giveaways WHERE guild_id=? AND ended=0 ORDER BY end LIMIT 20', ctx.guild.id)
        lines = [f'**{discord.utils.escape_markdown(prize)[:100]}** · <t:{end}:R> · [Jump](https://discord.com/channels/{ctx.guild.id}/{channel_id}/{message_id})'
                 for prize, end, channel_id, message_id in rows]
        await ctx.send(view=box(ui.TextDisplay('### Active Giveaways\n' + ('\n'.join(lines) or 'No active giveaways.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @giveaway.command(name="start", aliases=["create"], extras={"perm": "Manage Guild", "usage": "giveaway start <duration>\n<winners> <prize>"})
    @commands.has_permissions(manage_guild=True)
    async def g_start(self, ctx, duration: str, winners: int, *, prize: str):
        """Create a prize event with duration and number of winners."""
        secs = timeparse.parse(duration)
        if not secs or winners < 1 or winners > 20:
            return await show_usage(ctx)
        end = int(time.time() + secs)
        msg = await ctx.send(view=gw_view(prize, end, winners, ctx.author.id))
        await msg.add_reaction(GIFT)
        await db.execute("INSERT INTO giveaways VALUES (?, ?, ?, ?, ?, ?, ?, 0)", msg.id, ctx.guild.id, ctx.channel.id, prize, winners, end, ctx.author.id)
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass

    @commands.command(name="gend", extras={"perm": "Manage Guild", "usage": "gend <message_id>"})
    @commands.has_permissions(manage_guild=True)
    async def gend(self, ctx, message_id: int):
        """End a giveaway using the short syntax."""
        await self.g_end(ctx, message_id)

    @commands.command(name="greroll", extras={"perm": "Manage Guild", "usage": "greroll <message_id>"})
    @commands.has_permissions(manage_guild=True)
    async def greroll(self, ctx, message_id: int):
        """Reroll a finished giveaway using the short syntax."""
        await self.g_reroll(ctx, message_id)

    @commands.command(name="gstart", aliases=["gcreate"], hidden=True, extras={"perm": "Manage Server", "usage": "gstart <duration> [winners] <prize>"})
    @commands.has_permissions(manage_guild=True)
    async def gstart(self, ctx, duration: str, *, details: str):
        """Start a giveaway with an optional winner count."""
        parts = details.split(maxsplit=1)
        try:
            winners = int(parts[0]) if len(parts) == 2 else 1
            prize = parts[1] if len(parts) == 2 else details
        except ValueError:
            winners, prize = 1, details
        await self.g_start(ctx, duration, winners, prize=prize)

    async def _get(self, ctx, message_id):
        r = await db.fetchone("SELECT channel_id, prize, winners, end, host, ended FROM giveaways WHERE message_id=? AND guild_id=?", message_id, ctx.guild.id)
        if not r:
            await ctx.send(view=error("No giveaway found with that message ID."))
        return r

    @giveaway.command(name="edit", extras={"perm": "Manage Guild", "usage": "giveaway edit <message_id> <duration|-> <winners|-> [prize]"})
    @commands.has_permissions(manage_guild=True)
    async def g_edit(self, ctx, message_id: int, duration: str, winners: str, *, prize: str = None):
        """Update the details of an existing giveaway using the unique message ID."""
        r = await self._get(ctx, message_id)
        if not r or r[5]:
            return r and await ctx.send(view=error("That giveaway has already ended."))
        end = int(time.time() + timeparse.parse(duration)) if duration != "-" and timeparse.parse(duration) else r[3]
        w = int(winners) if winners.isdigit() else r[2]
        p = prize or r[1]
        await db.execute("UPDATE giveaways SET end=?, winners=?, prize=? WHERE message_id=?", end, w, p, message_id)
        ch = ctx.guild.get_channel(r[0])
        try:
            msg = await ch.fetch_message(message_id)
            await msg.edit(view=gw_view(p, end, w, r[4]))
        except (discord.HTTPException, AttributeError):
            pass
        await ctx.send(view=success("Giveaway updated."))

    async def finish(self, message_id, reroll=False):
        r = await db.fetchone("SELECT guild_id, channel_id, prize, winners, end, host FROM giveaways WHERE message_id=?", message_id)
        if not r:
            return None
        g = self.bot.get_guild(r[0])
        ch = g and g.get_channel(r[1])
        if not ch:
            await db.execute("UPDATE giveaways SET ended=1 WHERE message_id=?", message_id)
            return None
        try:
            msg = await ch.fetch_message(message_id)
        except discord.HTTPException:
            await db.execute("UPDATE giveaways SET ended=1 WHERE message_id=?", message_id)
            return None
        react = discord.utils.get(msg.reactions, emoji=GIFT)
        users = [u async for u in react.users() if not u.bot] if react else []
        won = random.sample(users, min(r[3], len(users)))
        await db.execute("UPDATE giveaways SET ended=1 WHERE message_id=?", message_id)
        if not reroll:
            await msg.edit(view=gw_view(r[2], min(r[4], int(time.time())), r[3], r[5], ended=True, won=[u.id for u in won]))
        text = (f"{GIFT} {'New winner' if reroll else 'Congratulations'} {', '.join(u.mention for u in won)}! You won **{r[2]}**!" if won
                else f"No valid entries for **{r[2]}**.")
        await msg.reply(text)
        return won

    @giveaway.command(name="end", extras={"perm": "Manage Guild", "usage": "giveaway end <message_id>"})
    @commands.has_permissions(manage_guild=True)
    async def g_end(self, ctx, message_id: int):
        """End a giveaway now."""
        r = await self._get(ctx, message_id)
        if r:
            if r[5]:
                return await ctx.send(view=error("That giveaway has already ended."))
            await self.finish(message_id)
            await ctx.send(view=success("Giveaway ended."))

    @giveaway.command(name="reroll", extras={"perm": "Manage Guild", "usage": "giveaway reroll <message_id>"})
    @commands.has_permissions(manage_guild=True)
    async def g_reroll(self, ctx, message_id: int):
        """Pick new winners for an ended giveaway."""
        r = await self._get(ctx, message_id)
        if r:
            if not r[5]:
                return await ctx.send(view=error("That giveaway hasn't ended yet."))
            await self.finish(message_id, reroll=True)

    @tasks.loop(seconds=15)
    async def loop(self):
        for (mid,) in await db.fetchall("SELECT message_id FROM giveaways WHERE ended=0 AND end<=?", int(time.time())):
            try:
                await self.finish(mid)
            except Exception as e:
                print(f"[giveaway] {mid}: {e!r}")

    @loop.before_loop
    async def _b(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Giveaways(bot))
