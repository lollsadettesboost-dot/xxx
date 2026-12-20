"""Birthday dates and server announcements."""
from datetime import date

import discord
from discord import ui
from discord.ext import commands, tasks

from utils import db
from utils.ui import box, error, success


class Birthdays(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.executescript('''
            CREATE TABLE IF NOT EXISTS birthdays (user_id INTEGER PRIMARY KEY, day INTEGER NOT NULL, month INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS birthday_channels (guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS birthday_announcements (
                guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, year INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id, year));
        ''')
        await db.conn.commit()
        self.announce_birthdays.start()

    async def cog_unload(self):
        self.announce_birthdays.cancel()

    @commands.group(name='birthday', invoke_without_command=True, case_insensitive=True,
                    extras={'usage': 'birthday [user]'})
    async def birthday(self, ctx, user: discord.User = None):
        """Show a user's saved birthday."""
        user = user or ctx.author
        row = await db.fetchone('SELECT day, month FROM birthdays WHERE user_id=?', user.id)
        name = discord.utils.escape_markdown(user.display_name)
        if not row:
            return await ctx.send(view=error(f'**{name}** has not set a birthday.'))
        await ctx.send(view=box(ui.TextDisplay(f'🎂 **{name}**: **{row[0]}/{row[1]}**')),
                       allowed_mentions=discord.AllowedMentions.none())

    @birthday.command(name='set', extras={'usage': 'birthday set <day> <month>'})
    async def birthday_set(self, ctx, day: int, month: int):
        """Save your birthday."""
        try:
            date(2000, month, day)
        except ValueError:
            return await ctx.send(view=error('Please enter a valid day and month.'))
        await db.execute('INSERT OR REPLACE INTO birthdays VALUES (?, ?, ?)', ctx.author.id, day, month)
        await ctx.send(view=success(f'Birthday set to **{day}/{month}**.'))

    @birthday.command(name='remove')
    async def birthday_remove(self, ctx):
        """Remove your saved birthday."""
        await db.execute('DELETE FROM birthdays WHERE user_id=?', ctx.author.id)
        await ctx.send(view=success('Birthday removed.'))

    @birthday.command(name='channel', extras={'perm': 'Manage Server', 'usage': 'birthday channel <channel>'})
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def birthday_channel(self, ctx, channel: discord.TextChannel):
        """Choose where birthday announcements are sent."""
        perms = channel.permissions_for(ctx.guild.me)
        if not perms.view_channel or not perms.send_messages:
            return await ctx.send(view=error('I cannot send messages in that channel.'))
        await db.execute('INSERT OR REPLACE INTO birthday_channels VALUES (?, ?)', ctx.guild.id, channel.id)
        await ctx.send(view=success(f'Birthday announcements will be sent in {channel.mention}.'))

    async def show_members(self, ctx, today_only):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        now = date.today()
        rows = await db.fetchall('SELECT user_id, day, month FROM birthdays ORDER BY month, day, user_id')
        lines = []
        for user_id, day, month in rows:
            member = ctx.guild.get_member(user_id)
            if member and (not today_only or (day, month) == (now.day, now.month)):
                lines.append(f'**{discord.utils.escape_markdown(member.display_name)}** — {day}/{month}')
        await ctx.send(view=box(ui.TextDisplay('### Birthdays\n' + ('\n'.join(lines[:20]) or 'No birthdays found.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @birthday.command(name='list')
    @commands.guild_only()
    async def birthday_list(self, ctx):
        """List saved birthdays for this server."""
        await self.show_members(ctx, False)

    @birthday.command(name='today')
    @commands.guild_only()
    async def birthday_today(self, ctx):
        """Show today's birthdays in this server."""
        await self.show_members(ctx, True)

    @tasks.loop(hours=1)
    async def announce_birthdays(self):
        today = date.today()
        birthdays = await db.fetchall('SELECT user_id FROM birthdays WHERE day=? AND month=?', today.day, today.month)
        channels = await db.fetchall('SELECT guild_id, channel_id FROM birthday_channels')
        for guild_id, channel_id in channels:
            guild = self.bot.get_guild(guild_id)
            channel = guild and guild.get_channel(channel_id)
            if not channel:
                continue
            for (user_id,) in birthdays:
                if not guild.get_member(user_id):
                    continue
                if await db.fetchone('SELECT 1 FROM birthday_announcements WHERE guild_id=? AND user_id=? AND year=?', guild_id, user_id, today.year):
                    continue
                try:
                    await channel.send(view=box(ui.TextDisplay(f'🎂 Happy Birthday <@{user_id}>!')),
                                       allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user_id)]))
                except discord.HTTPException:
                    continue
                await db.execute('INSERT OR IGNORE INTO birthday_announcements VALUES (?, ?, ?)', guild_id, user_id, today.year)

    @announce_birthdays.before_loop
    async def before_announcements(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Birthdays(bot))
