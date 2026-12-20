"""Opt-in monitoring for restricted roles and permissions."""
import asyncio
import json
import logging
import weakref

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import ACCENT, box, error, success

PERMISSIONS = {
    'Administrator': 'administrator', 'Manage Server': 'manage_guild', 'Manage Roles': 'manage_roles',
    'Manage Channels': 'manage_channels', 'Kick Members': 'kick_members', 'Ban Members': 'ban_members',
    'Manage Messages': 'manage_messages', 'Manage Webhooks': 'manage_webhooks',
    'Manage Emojis': 'manage_expressions', 'Mention Everyone': 'mention_everyone',
    'View Audit Log': 'view_audit_log', 'Moderate Members': 'moderate_members',
    'Manage Nicknames': 'manage_nicknames', 'Move Members': 'move_members', 'Manage Threads': 'manage_threads',
}


class RiskPermissionSelect(ui.Select):
    def __init__(self, author_id, current):
        self.author_id = author_id
        options = [discord.SelectOption(label=name, value=key, default=key in current) for name, key in PERMISSIONS.items()]
        super().__init__(placeholder='Choose monitored permissions', min_values=0, max_values=len(options), options=options)

    async def callback(self, interaction):
        if interaction.user.id != self.author_id or not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message('This panel requires its administrator.', ephemeral=True)
        selected = [value for value in self.values if value in PERMISSIONS.values()]
        await db.execute('INSERT INTO risk_config (guild_id, permissions) VALUES (?, ?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET permissions=excluded.permissions',
                         interaction.guild_id, json.dumps(selected))
        await interaction.response.send_message('Monitored permissions updated.', ephemeral=True)


class RiskSecurity(commands.Cog):
    def __init__(self):
        self.role_locks = weakref.WeakValueDictionary()

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS risk_config (guild_id INTEGER PRIMARY KEY, action TEXT NOT NULL DEFAULT 'strip', permissions TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS risk_roles (guild_id INTEGER NOT NULL, role_id INTEGER NOT NULL, PRIMARY KEY(guild_id,role_id));
        CREATE TABLE IF NOT EXISTS risk_exemptions (guild_id INTEGER NOT NULL, target_id INTEGER NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(guild_id,target_id,kind));
        ''')
        await db.conn.commit()

    async def config(self, guild_id):
        row = await db.fetchone('SELECT action,permissions FROM risk_config WHERE guild_id=?', guild_id)
        if not row:
            return 'strip', set()
        try:
            values = set(json.loads(row[1])) & set(PERMISSIONS.values())
        except (ValueError, TypeError):
            values = set()
        return row[0], values

    @commands.group(name='riskyroles', aliases=['riskyrole', 'risky-roles'], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def riskyroles(self, ctx):
        """Configure actions for members newly assigned restricted roles."""
        await self.show_roles(ctx)

    async def show_roles(self, ctx):
        action, _ = await self.config(ctx.guild.id)
        rows = await db.fetchall('SELECT role_id FROM risk_roles WHERE guild_id=?', ctx.guild.id)
        roles = ', '.join(f'<@&{row[0]}>' for row in rows) or 'None.'
        await ctx.send(view=box(ui.TextDisplay(f'### Risky Roles\n{roles[:3000]}\n**Action:** {action}\n'
                                               '-# Use `riskyroles add/remove/action/list`.')),
                       allowed_mentions=discord.AllowedMentions.none())

    @riskyroles.command(name='list')
    @commands.has_guild_permissions(administrator=True)
    async def risky_list(self, ctx):
        await self.show_roles(ctx)

    @riskyroles.command(name='add')
    @commands.has_guild_permissions(administrator=True)
    async def risky_add(self, ctx, role: discord.Role):
        if role.is_default() or role.managed:
            return await ctx.send(view=error('Choose an ordinary assignable role.'))
        action, _ = await self.config(ctx.guild.id)
        perm = {'strip': 'manage_roles', 'kick': 'kick_members', 'ban': 'ban_members'}[action]
        if not getattr(ctx.guild.me.guild_permissions, perm) or role >= ctx.guild.me.top_role:
            return await ctx.send(view=error('I need the action permission and a higher role to enforce that setting.'))
        await db.execute('INSERT OR IGNORE INTO risk_roles VALUES (?, ?)', ctx.guild.id, role.id)
        await ctx.send(view=success(f'Risky role configured. New assignments trigger **{action}**.'))

    @riskyroles.command(name='remove')
    @commands.has_guild_permissions(administrator=True)
    async def risky_remove(self, ctx, role: discord.Role):
        await db.execute('DELETE FROM risk_roles WHERE guild_id=? AND role_id=?', ctx.guild.id, role.id)
        await ctx.send(view=success('Role removed from risky roles.'))

    @riskyroles.command(name='action')
    @commands.has_guild_permissions(administrator=True)
    async def risky_action(self, ctx, action: str):
        action = action.lower()
        if action not in ('strip', 'kick', 'ban'):
            return await ctx.send(view=error('Choose `strip`, `kick` or `ban`.'))
        perm = {'strip': 'manage_roles', 'kick': 'kick_members', 'ban': 'ban_members'}[action]
        if not getattr(ctx.guild.me.guild_permissions, perm):
            return await ctx.send(view=error(f'I need the {perm.replace("_", " ")} permission.'))
        await db.execute('INSERT INTO risk_config (guild_id, action) VALUES (?, ?) '
                         'ON CONFLICT(guild_id) DO UPDATE SET action=excluded.action', ctx.guild.id, action)
        await ctx.send(view=success(f'Risky role action set to **{action}**.'))

    @commands.command(name='riskypermission', aliases=['riskyperm', 'riskyperms'])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def riskypermission(self, ctx):
        """Select permissions to monitor on new roles and role edits."""
        _, current = await self.config(ctx.guild.id)
        row = ui.ActionRow()
        row.add_item(RiskPermissionSelect(ctx.author.id, current))
        view = ui.LayoutView(timeout=300)
        view.add_item(ui.Container(ui.TextDisplay('### Risky Permissions\nNewly assigned roles with monitored permissions are removed; newly granted monitored permissions are reverted.'), row, accent_colour=ACCENT))
        await ctx.send(view=view)

    @commands.group(name='riskexempt', invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def riskexempt(self, ctx):
        """Manage exemptions for risky-role monitoring only."""
        rows = await db.fetchall('SELECT target_id,kind FROM risk_exemptions WHERE guild_id=?', ctx.guild.id)
        lines = [f'<@&{target}>' if kind == 'role' else f'<@{target}>' for target, kind in rows]
        await ctx.send(view=box(ui.TextDisplay('### Risk Monitor Exemptions\n' + (', '.join(lines)[:3000] or 'None.') +
                                                '\n-# These do not change the AntiNuke whitelist.')),
                       allowed_mentions=discord.AllowedMentions.none())

    async def set_exemption(self, ctx, target, add):
        kind = 'role' if isinstance(target, discord.Role) else 'user'
        if add:
            await db.execute('INSERT OR IGNORE INTO risk_exemptions VALUES (?, ?, ?)', ctx.guild.id, target.id, kind)
        else:
            await db.execute('DELETE FROM risk_exemptions WHERE guild_id=? AND target_id=? AND kind=?', ctx.guild.id, target.id, kind)
        await ctx.send(view=success('Risk monitor exemption ' + ('added.' if add else 'removed.')))

    @riskexempt.command(name='add')
    @commands.has_guild_permissions(administrator=True)
    async def exempt_add(self, ctx, target: discord.Member | discord.Role):
        await self.set_exemption(ctx, target, True)

    @riskexempt.command(name='remove')
    @commands.has_guild_permissions(administrator=True)
    async def exempt_remove(self, ctx, target: discord.Member | discord.Role):
        await self.set_exemption(ctx, target, False)

    async def exempt(self, member, old_roles):
        rows = await db.fetchall('SELECT target_id,kind FROM risk_exemptions WHERE guild_id=?', member.guild.id)
        old_ids = {role.id for role in old_roles}
        return any((kind == 'user' and target == member.id) or (kind == 'role' and target in old_ids)
                   for target, kind in rows)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if not after.guild.me or before.roles == after.roles or after.id in (after.guild.owner_id, after.guild.me.id):
            return
        old_ids = {role.id for role in before.roles}
        added = [role for role in after.roles if role.id not in old_ids]
        if not added or await self.exempt(after, before.roles):
            return
        action, permissions = await self.config(after.guild.id)
        risk_ids = {row[0] for row in await db.fetchall('SELECT role_id FROM risk_roles WHERE guild_id=?', after.guild.id)}
        risky = [role for role in added if role.id in risk_ids]
        me = after.guild.me
        if risky and action in ('kick', 'ban'):
            if after.top_role >= me.top_role:
                return
            if getattr(me.guild_permissions, f'{action}_members'):
                try:
                    if action == 'kick':
                        await after.kick(reason='Restricted role assigned')
                    else:
                        await after.ban(reason='Restricted role assigned', delete_message_seconds=0)
                except discord.HTTPException:
                    logging.exception('Could not act on restricted role assignment; trying role removal')
                else:
                    return
        removable = [role for role in added if not role.managed and role < me.top_role and
                     (role.id in risk_ids or any(getattr(role.permissions, name) for name in permissions))]
        if removable and me.guild_permissions.manage_roles:
            try:
                await after.remove_roles(*removable, reason='Restricted role or permission assigned')
            except discord.HTTPException:
                logging.exception('Could not remove restricted roles')

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        if not after.guild.me or before.permissions == after.permissions or after.managed:
            return
        _, monitored = await self.config(after.guild.id)
        mask = sum(discord.Permissions.VALID_FLAGS[name] for name in monitored)
        added = ~before.permissions.value & after.permissions.value & mask
        if not added or not after.guild.me.guild_permissions.manage_roles:
            return
        lock = self.role_locks.setdefault((after.guild.id, after.id), asyncio.Lock())
        async with lock:
            try:
                roles = await after.guild.fetch_roles()
                latest = discord.utils.get(roles, id=after.id)
                if not latest or latest.managed or latest >= after.guild.me.top_role:
                    return
                _, current_monitored = await self.config(after.guild.id)
                current_mask = sum(discord.Permissions.VALID_FLAGS[name] for name in current_monitored)
                remove = added & latest.permissions.value & current_mask
                if remove:
                    await latest.edit(permissions=discord.Permissions(latest.permissions.value & ~remove), reason='Reverting monitored risky permissions')
            except discord.HTTPException:
                logging.exception('Could not revert a restricted permission')


async def setup(bot):
    await bot.add_cog(RiskSecurity())
