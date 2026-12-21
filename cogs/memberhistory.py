"""Member and identity history gathered from future Discord events."""
import json
import time

import discord
from discord import ui
from discord.ext import commands
from cogs.rolecontrols import can_manage_member, can_manage_role
from utils import db
from utils.ui import box, error, success


class MemberHistory(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.executescript('''
          CREATE TABLE IF NOT EXISTS identity_history (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
              guild_id INTEGER, kind TEXT NOT NULL, value TEXT NOT NULL, created INTEGER NOT NULL);
          CREATE INDEX IF NOT EXISTS identity_history_user ON identity_history(user_id, kind, id);
          CREATE TABLE IF NOT EXISTS avatar_history_settings (user_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS member_leaves (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, created INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS member_role_snapshots (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
              role_ids TEXT NOT NULL, PRIMARY KEY(guild_id, user_id));
          CREATE TABLE IF NOT EXISTS temporary_roles (guild_id INTEGER, user_id INTEGER, role_id INTEGER,
              expires INTEGER NOT NULL, channel_id INTEGER, PRIMARY KEY(guild_id,user_id,role_id));
          CREATE TABLE IF NOT EXISTS temporary_role_exclusions (guild_id INTEGER, user_id INTEGER, role_id INTEGER,
              expires INTEGER NOT NULL, PRIMARY KEY(guild_id,user_id,role_id));
        ''')
        await db.conn.commit()

    async def record(self, user_id, guild_id, kind, value, limit):
        async with db.transaction() as connection:
            if kind == 'avatar':
                async with connection.execute('SELECT enabled FROM avatar_history_settings WHERE user_id=?', (user_id,)) as cursor:
                    setting = await cursor.fetchone()
                if setting and not setting[0]:
                    return
            await connection.execute('INSERT INTO identity_history (user_id,guild_id,kind,value,created) VALUES (?,?,?,?,?)',
                                     (user_id, guild_id, kind, value, int(time.time())))
            if guild_id is None:
                await connection.execute('DELETE FROM identity_history WHERE user_id=? AND kind=? AND guild_id IS NULL AND id NOT IN '
                                         '(SELECT id FROM identity_history WHERE user_id=? AND kind=? AND guild_id IS NULL ORDER BY id DESC LIMIT ?)',
                                         (user_id, kind, user_id, kind, limit))
            else:
                await connection.execute('DELETE FROM identity_history WHERE user_id=? AND kind=? AND guild_id=? AND id NOT IN '
                                         '(SELECT id FROM identity_history WHERE user_id=? AND kind=? AND guild_id=? ORDER BY id DESC LIMIT ?)',
                                         (user_id, kind, guild_id, user_id, kind, guild_id, limit))

    @commands.Cog.listener()
    async def on_user_update(self, before, after):
        if before.display_avatar.url != after.display_avatar.url:
            await self.record(after.id, None, 'avatar', str(after.display_avatar.with_size(512).url), 10)
        if before.name != after.name:
            await self.record(after.id, None, 'username', before.name, 15)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.nick and before.nick != after.nick:
            await self.record(after.id, after.guild.id, 'nickname', before.nick, 15)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        now = int(time.time())
        async with db.transaction() as connection:
            await connection.execute('INSERT INTO member_leaves (guild_id,created) VALUES (?,?)', (member.guild.id, now))
            await connection.execute('DELETE FROM member_leaves WHERE guild_id=? AND id NOT IN '
                                     '(SELECT id FROM member_leaves WHERE guild_id=? ORDER BY id DESC LIMIT 500)', (member.guild.id, member.guild.id))
            async with connection.execute('SELECT role_id FROM temporary_roles WHERE guild_id=? AND user_id=? UNION '
                                          'SELECT role_id FROM temporary_role_exclusions WHERE guild_id=? AND user_id=? AND expires>=?',
                                          (member.guild.id, member.id, member.guild.id, member.id, now)) as cursor:
                temporary = {role_id for (role_id,) in await cursor.fetchall()}
            roles = [role.id for role in member.roles if not role.is_default() and role.id not in temporary]
            await connection.execute('INSERT OR REPLACE INTO member_role_snapshots VALUES (?,?,?)',
                                     (member.guild.id, member.id, json.dumps(roles)))

    @commands.command(name='namehistory')
    @commands.guild_only()
    async def namehistory(self, ctx, user: discord.User = None):
        user = user or ctx.author
        rows = await db.fetchall("SELECT kind,value,created FROM identity_history WHERE user_id=? AND "
                                 "(guild_id IS NULL OR guild_id=?) AND kind IN ('username','nickname') ORDER BY id DESC LIMIT 15", user.id, ctx.guild.id)
        lines = [f'**{discord.utils.escape_markdown(value)}** ({kind}) — <t:{created}:R>' for kind, value, created in rows]
        await ctx.send(view=box(ui.TextDisplay('### Name History\n' + ('\n'.join(lines) or 'No changes recorded yet.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.group(name='avatarhistory', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def avatarhistory(self, ctx, user: discord.User = None):
        user = user or ctx.author
        rows = await db.fetchall("SELECT value,created FROM identity_history WHERE user_id=? AND kind='avatar' AND guild_id IS NULL ORDER BY id DESC LIMIT 10", user.id)
        setting = await db.fetchone('SELECT enabled FROM avatar_history_settings WHERE user_id=?', user.id)
        if not rows and setting and not setting[0]:
            prefix = getattr(ctx, 'clean_prefix', None) or getattr(ctx, 'prefix', ',')
            message = (f'Avatar history is off. Turn it on with `{prefix}avatarhistory on`.'
                       if user.id == ctx.author.id else 'Avatar history is off for this user.')
            return await ctx.send(view=error(message))
        lines = [f'[{i}. Avatar]({url}) — <t:{created}:R>' for i, (url, created) in enumerate(rows, 1)]
        await ctx.send(view=box(ui.TextDisplay('### Avatar History\n' + ('\n'.join(lines) or 'No changes recorded yet.'))),
                       allowed_mentions=discord.AllowedMentions.none())

    @avatarhistory.command(name='on')
    @commands.guild_only()
    async def avatarhistory_on(self, ctx):
        """Enable recording your avatar changes."""
        await db.execute('INSERT INTO avatar_history_settings(user_id,enabled) VALUES (?,1) '
                         'ON CONFLICT(user_id) DO UPDATE SET enabled=1', ctx.author.id)
        await ctx.send(view=success('Avatar history is on. Liability will save your avatar when it changes.'))

    @avatarhistory.command(name='off')
    @commands.guild_only()
    async def avatarhistory_off(self, ctx):
        """Stop recording your avatar changes; existing history is retained."""
        await db.execute('INSERT INTO avatar_history_settings(user_id,enabled) VALUES (?,0) '
                         'ON CONFLICT(user_id) DO UPDATE SET enabled=0', ctx.author.id)
        await ctx.send(view=success('Avatar history is off. Existing history is retained.'))

    @commands.command(name='clearnames')
    @commands.guild_only()
    async def clearnames(self, ctx, user: discord.User = None):
        user = user or ctx.author
        if user.id == ctx.author.id:
            await db.execute("DELETE FROM identity_history WHERE user_id=? AND kind IN ('username','nickname')", user.id)
        elif ctx.author.guild_permissions.manage_guild:
            await db.execute("DELETE FROM identity_history WHERE user_id=? AND guild_id=? AND kind='nickname'", user.id, ctx.guild.id)
        else:
            raise commands.MissingPermissions(['manage_guild'])
        await ctx.send(view=success('Name history cleared.'))

    @commands.command(name='churn')
    @commands.guild_only()
    async def churn(self, ctx):
        row = await db.fetchone('SELECT COUNT(*) FROM member_leaves WHERE guild_id=? AND created>=?', ctx.guild.id, int(time.time()) - 7 * 86400)
        count = row[0]
        rate = count / ctx.guild.member_count * 100 if ctx.guild.member_count else 0
        await ctx.send(view=box(ui.TextDisplay(f'### Member Churn (7 days)\n**{count}** members left · **{rate:.2f}%** of current membership.\n-# Tracking begins when this feature is enabled.')))

    @commands.command(name='funnel')
    @commands.guild_only()
    async def funnel(self, ctx):
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        now = discord.utils.utcnow()
        buckets = [0, 0, 0, 0]
        for member in ctx.guild.members:
            if member.joined_at:
                days = (now - member.joined_at).total_seconds() / 86400
                buckets[0 if days < 1 else 1 if days < 7 else 2 if days < 30 else 3] += 1
        await ctx.send(view=box(ui.TextDisplay('### Member Join Funnel\n' + '\n'.join(f'**{label}:** {count}' for label, count in zip(('Today', 'This week', 'This month', 'Older'), buckets)))))

    @commands.command(name='newusers')
    @commands.guild_only()
    async def newusers(self, ctx):
        if not ctx.guild.chunked:
            await ctx.guild.chunk(cache=True)
        now = discord.utils.utcnow()
        members = sorted((m for m in ctx.guild.members if m.joined_at and (now - m.joined_at).total_seconds() < 172800), key=lambda m: m.joined_at, reverse=True)[:20]
        lines = [f'**{discord.utils.escape_markdown(m.display_name)}** — <t:{int(m.joined_at.timestamp())}:R>' for m in members]
        await ctx.send(view=box(ui.TextDisplay('### New Members (48h)\n' + ('\n'.join(lines) or 'None.'))), allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='recover')
    @commands.guild_only()
    @commands.has_guild_permissions(manage_roles=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def recover(self, ctx, member: discord.Member):
        if not can_manage_member(ctx, member):
            return await ctx.send(view=error('That member is above your or my highest role.'))
        row = await db.fetchone('SELECT role_ids FROM member_role_snapshots WHERE guild_id=? AND user_id=?', ctx.guild.id, member.id)
        if not row:
            return await ctx.send(view=error('No saved roles for that member.'))
        roles = [ctx.guild.get_role(role_id) for role_id in json.loads(row[0])]
        roles = [role for role in roles if role and role not in member.roles and can_manage_role(ctx, role)]
        count = 0
        for role in roles:
            try:
                await member.add_roles(role, reason=f'Restored by {ctx.author}')
                count += 1
            except discord.HTTPException:
                pass
        await ctx.send(view=success(f'Restored **{count}** roles.'))


async def setup(bot):
    await bot.add_cog(MemberHistory(bot))
