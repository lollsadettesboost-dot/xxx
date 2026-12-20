"""Store the source's informational per-action security settings."""
import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.checks import owner_or_extraowner, premium
from utils.ui import box, error, success

ACTIONS = ('ban', 'kick', 'role_delete', 'role_create', 'channel_delete', 'channel_create',
           'bot_add', 'dangerous_perm', 'admin_role', 'prune', 'invites')
PUNISHMENTS = ('ban', 'kick', 'strip', 'timeout')
NOTE = 'Stored for reference; the current AntiNuke still acts immediately and does not enforce per-action settings.'


class SecurityLimits(commands.Cog):
    async def cog_load(self):
        await db.conn.execute('CREATE TABLE IF NOT EXISTS security_action_settings (guild_id INTEGER, action TEXT, count INTEGER, seconds INTEGER, punishment TEXT, PRIMARY KEY(guild_id,action))')
        await db.conn.commit()

    @commands.command(name='setlimit')
    @commands.guild_only()
    @owner_or_extraowner()
    @premium('ANTINUKE_PREMIUM')
    async def setlimit(self, ctx, action: str, count: int, seconds: int = 10):
        """Store an informational per-action limit."""
        action = action.lower()
        if action not in ACTIONS or not 1 <= count <= 1_000_000 or not 1 <= seconds <= 1_000_000:
            return await ctx.send(view=error('Choose a valid action and positive count and seconds.'))
        await db.execute('INSERT INTO security_action_settings (guild_id, action, count, seconds) VALUES (?, ?, ?, ?) '
                         'ON CONFLICT(guild_id,action) DO UPDATE SET count=excluded.count, seconds=excluded.seconds',
                         ctx.guild.id, action, count, seconds)
        await ctx.send(view=success(f'Saved `{action}`: **{count}** per **{seconds}s**.\n{NOTE}'))

    @commands.command(name='setpunishment')
    @commands.guild_only()
    @owner_or_extraowner()
    @premium('ANTINUKE_PREMIUM')
    async def setpunishment(self, ctx, action: str, punishment: str):
        """Store an informational punishment for one action or all actions."""
        action, punishment = action.lower(), punishment.lower()
        if (action not in ACTIONS and action != 'all') or punishment not in PUNISHMENTS:
            return await ctx.send(view=error('Choose a valid action or `all`, and ban, kick, strip or timeout.'))
        targets = ACTIONS if action == 'all' else (action,)
        for target in targets:
            await db.execute('INSERT INTO security_action_settings (guild_id, action, punishment) VALUES (?, ?, ?) '
                             'ON CONFLICT(guild_id,action) DO UPDATE SET punishment=excluded.punishment',
                             ctx.guild.id, target, punishment)
        await ctx.send(view=success(f'Saved `{action}` punishment: **{punishment}**.\n{NOTE}'))

    @commands.command(name='antilimit')
    @commands.guild_only()
    @owner_or_extraowner()
    @premium('ANTINUKE_PREMIUM')
    async def antilimit(self, ctx):
        """Show stored per-action settings."""
        rows = await db.fetchall('SELECT action,count,seconds,punishment FROM security_action_settings WHERE guild_id=? ORDER BY action', ctx.guild.id)
        lines = []
        for action, count, seconds, punishment in rows:
            parts = ([f'{count}/{seconds}s'] if count is not None else []) + ([punishment] if punishment else [])
            lines.append(f'`{action}` — {", ".join(parts)}')
        await ctx.send(view=box(ui.TextDisplay('### Stored Action Settings\n' + ('\n'.join(lines) or 'None.') + '\n-# ' + NOTE)),
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SecurityLimits())
