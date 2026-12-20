"""Opt-in cross-server perks synchronized with real Discord boosts."""
import asyncio
import logging
import weakref

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.components import send_confirm
from utils.ui import box, error, success

DEFAULT_MESSAGES = {'boost': 'Thanks for boosting, {user}!', 'unboost': 'Your boost ended, {user}.', 'ping': '{user}'}
FIELDS = ('enabled', 'source_id', 'target_id', 'discord_role', 'custom_role', 'access_role', 'denied_role', 'ping_channel',
          'boost_message', 'unboost_message', 'ping_message')


def boosting(member, discord_role):
    return bool(member and (member.premium_since or any(role.id == discord_role for role in member.roles)))


def manageable(role, guild):
    return bool(role and guild.me and not role.managed and not role.is_default() and role < guild.me.top_role)


class Perks(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = weakref.WeakValueDictionary()
        self.reconciling = False

    async def cog_load(self):
        await db.conn.executescript('''
        CREATE TABLE IF NOT EXISTS perks_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0,
            source_id INTEGER, target_id INTEGER, discord_role INTEGER, custom_role INTEGER,
            access_role INTEGER, denied_role INTEGER, ping_channel INTEGER,
            boost_message TEXT, unboost_message TEXT, ping_message TEXT);
        CREATE TABLE IF NOT EXISTS perks_manual_removals (source_id INTEGER NOT NULL, role_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, PRIMARY KEY(source_id,role_id,user_id));
        ''')
        await db.conn.commit()

    def lock_for(self, user_id):
        return self.locks.setdefault(user_id, asyncio.Lock())

    async def wait_for_active(self):
        for lock in list(self.locks.values()):
            async with lock:
                pass

    async def config(self):
        row = await db.fetchone('SELECT ' + ','.join(FIELDS) + ' FROM perks_settings WHERE id=1')
        values = dict(zip(FIELDS, row or (0, None, None, None, None, None, None, None, None, None, None)))
        for kind, default in DEFAULT_MESSAGES.items():
            values[kind + '_message'] = values[kind + '_message'] or default
        return values

    async def set_field(self, field, value):
        if field not in FIELDS:
            raise ValueError('Invalid perks setting.')
        await db.execute(f'INSERT INTO perks_settings (id,{field}) VALUES (1,?) ON CONFLICT(id) DO UPDATE SET {field}=excluded.{field}', value)

    async def configured(self, cfg):
        source, target = self.bot.get_guild(cfg['source_id']), self.bot.get_guild(cfg['target_id'])
        if not source or not target or not source.me or not target.me:
            return None
        roles = [source.get_role(cfg['discord_role']), source.get_role(cfg['custom_role']),
                 target.get_role(cfg['access_role']), target.get_role(cfg['denied_role'])]
        if (not all(roles) or len({roles[2].id, roles[3].id}) != 2 or
                not source.me.guild_permissions.manage_roles or not target.me.guild_permissions.manage_roles or
                not manageable(roles[1], source) or not manageable(roles[2], target) or not manageable(roles[3], target)):
            return None
        return source, target, roles

    async def fetch_member(self, guild, user_id):
        try:
            return await guild.fetch_member(user_id), False
        except discord.NotFound:
            return None, False
        except (discord.HTTPException, asyncio.TimeoutError):
            return None, True

    async def update_access(self, target_member, cfg, has_access):
        guild = target_member.guild
        access, denied = guild.get_role(cfg['access_role']), guild.get_role(cfg['denied_role'])
        if (target_member.id == guild.owner_id or target_member.id == guild.me.id or
                target_member.top_role >= guild.me.top_role or not guild.me.guild_permissions.manage_roles or
                not manageable(access, guild) or not manageable(denied, guild)):
            return False
        roles = {role.id for role in target_member.roles}
        try:
            if has_access:
                if access.id not in roles:
                    await target_member.add_roles(access, reason='Perks boost synchronization')
                if denied.id in roles:
                    await target_member.remove_roles(denied, reason='Perks boost synchronization')
            else:
                if access.id in roles:
                    await target_member.remove_roles(access, reason='Perks boost synchronization')
                if denied.id not in roles:
                    await target_member.add_roles(denied, reason='Perks boost synchronization')
        except discord.HTTPException:
            logging.exception('Could not synchronize perks roles')
            return False
        return True

    async def reconcile(self, cfg, user_id):
        current = await self.config()
        if not current['enabled'] or any(current[key] != cfg[key] for key in ('source_id', 'target_id', 'discord_role', 'custom_role', 'access_role', 'denied_role')):
            return False, False
        guilds = await self.configured(current)
        if not guilds:
            return False, False
        source, target, _ = guilds
        source_member, source_error = await self.fetch_member(source, user_id)
        target_member, target_error = await self.fetch_member(target, user_id)
        if source_error or target_error:
            return False, False
        if not target_member or target_member.bot:
            return True, False
        ok = await self.update_access(target_member, current, boosting(source_member, current['discord_role']))
        return ok, True

    async def send_boost_message(self, cfg, member, is_boosting):
        key = 'boost_message' if is_boosting else 'unboost_message'
        text = cfg[key].replace('{user}', member.mention)[:1800]
        try:
            await member.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
        if is_boosting and cfg['ping_channel']:
            channel = member.guild.get_channel(cfg['ping_channel'])
            if channel:
                try:
                    await channel.send(cfg['ping_message'].replace('{user}', member.mention)[:1800], delete_after=5,
                                       allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False))
                except discord.HTTPException:
                    pass

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        cfg = await self.config()
        if not cfg['enabled'] or after.guild.id != cfg['source_id'] or after.bot:
            return
        before_ids, after_ids = {r.id for r in before.roles}, {r.id for r in after.roles}
        custom_id = cfg['custom_role']
        if custom_id in before_ids and custom_id not in after_ids and boosting(after, cfg['discord_role']):
            await db.execute('INSERT OR IGNORE INTO perks_manual_removals VALUES (?,?,?)', cfg['source_id'], custom_id, after.id)
        elif custom_id not in before_ids and custom_id in after_ids:
            await db.execute('DELETE FROM perks_manual_removals WHERE source_id=? AND role_id=? AND user_id=?', cfg['source_id'], custom_id, after.id)
        was, now = boosting(before, cfg['discord_role']), boosting(after, cfg['discord_role'])
        if was == now:
            return
        async with self.lock_for(after.id):
            if not now:
                await asyncio.sleep(30)
            source, target = self.bot.get_guild(cfg['source_id']), self.bot.get_guild(cfg['target_id'])
            if not source or not target:
                return
            member, failed = await self.fetch_member(source, after.id)
            if failed or not member or boosting(member, cfg['discord_role']) != now:
                return
            current = await self.config()
            if not current['enabled'] or any(current[key] != cfg[key] for key in ('source_id', 'target_id', 'discord_role', 'custom_role', 'access_role', 'denied_role')):
                return
            role = source.get_role(cfg['custom_role'])
            if manageable(role, source) and member.top_role < source.me.top_role:
                ids = {r.id for r in member.roles}
                manual = await db.fetchone('SELECT 1 FROM perks_manual_removals WHERE source_id=? AND role_id=? AND user_id=?', cfg['source_id'], custom_id, member.id)
                try:
                    if now and role.id not in ids and not manual:
                        await member.add_roles(role, reason='Perks boost synchronization')
                    elif not now and role.id in ids:
                        await member.remove_roles(role, reason='Perks boost synchronization')
                except discord.HTTPException:
                    logging.exception('Could not synchronize custom booster role')
            await self.reconcile(cfg, member.id)
            await self.send_boost_message(current, member, now)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        cfg = await self.config()
        if cfg['enabled'] and member.guild.id == cfg['target_id'] and not member.bot:
            async with self.lock_for(member.id):
                await self.reconcile(cfg, member.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        cfg = await self.config()
        if cfg['enabled'] and member.guild.id == cfg['source_id'] and not member.bot:
            async with self.lock_for(member.id):
                await self.reconcile(cfg, member.id)

    @commands.group(name='perks', invoke_without_command=True, case_insensitive=True, hidden=True)
    @commands.guild_only()
    @commands.is_owner()
    async def perks(self, ctx):
        """Configure boost perks across two servers."""
        cfg = await self.config()
        text = (f'### Booster Perks\n**Status:** {"On" if cfg["enabled"] else "Off"}\n'
                f'**Source:** `{cfg["source_id"] or "Not set"}` · **Target:** `{cfg["target_id"] or "Not set"}`\n'
                f'**Roles:** `{cfg["discord_role"] or "—"}` / `{cfg["custom_role"] or "—"}` / `{cfg["access_role"] or "—"}` / `{cfg["denied_role"] or "—"}`\n'
                f'**Ping channel:** `{cfg["ping_channel"] or "Not set"}`\n'
                '-# Commands: servers, roles, channel, on, off. Use `setmsg` and `viewmsg` for messages.')
        await ctx.send(view=box(ui.TextDisplay(text)))

    @perks.command(name='servers')
    @commands.is_owner()
    async def servers(self, ctx, source_id: int, target_id: int):
        if source_id == target_id or not self.bot.get_guild(source_id) or not self.bot.get_guild(target_id):
            return await ctx.send(view=error('Choose two different servers where the bot is present.'))
        # Changing servers disables synchronization until roles are configured again.
        await db.execute('INSERT INTO perks_settings (id,enabled,source_id,target_id,discord_role,custom_role,access_role,denied_role,ping_channel) '
                         'VALUES (1,0,?,?,NULL,NULL,NULL,NULL,NULL) ON CONFLICT(id) DO UPDATE SET enabled=0,source_id=excluded.source_id,target_id=excluded.target_id,discord_role=NULL,custom_role=NULL,access_role=NULL,denied_role=NULL,ping_channel=NULL', source_id, target_id)
        await self.wait_for_active()
        await ctx.send(view=success('Perks servers updated. Set roles and enable perks again.'))

    @perks.command(name='roles')
    @commands.is_owner()
    async def roles(self, ctx, discord_role: int, custom_role: int, access_role: int, denied_role: int):
        cfg = await self.config()
        values = (discord_role, custom_role, access_role, denied_role)
        candidate = dict(cfg, discord_role=discord_role, custom_role=custom_role, access_role=access_role, denied_role=denied_role)
        if not await self.configured(candidate) or discord_role == custom_role:
            return await ctx.send(view=error('Check the role IDs, role hierarchy and my Manage Roles permission in both servers.'))
        await db.execute('INSERT INTO perks_settings (id,enabled,discord_role,custom_role,access_role,denied_role) VALUES (1,0,?,?,?,?) '
                         'ON CONFLICT(id) DO UPDATE SET enabled=0,discord_role=excluded.discord_role,custom_role=excluded.custom_role,access_role=excluded.access_role,denied_role=excluded.denied_role', *values)
        await self.wait_for_active()
        await ctx.send(view=success('Perks roles updated. Enable perks again to apply future changes.'))

    @perks.command(name='channel')
    @commands.is_owner()
    async def channel(self, ctx, channel_id: int):
        cfg = await self.config()
        source = self.bot.get_guild(cfg['source_id'])
        channel = source and source.get_channel(channel_id)
        if not source or not source.me or not channel or not hasattr(channel, 'send') or not channel.permissions_for(source.me).send_messages:
            return await ctx.send(view=error('Choose a source-server channel where I can send messages.'))
        await self.set_field('ping_channel', channel_id)
        await ctx.send(view=success('Perks ping channel updated.'))

    @perks.command(name='on')
    @commands.is_owner()
    async def on(self, ctx):
        cfg = await self.config()
        if not await self.configured(cfg):
            return await ctx.send(view=error('Configure both servers and manageable roles first.'))
        await self.set_field('enabled', 1)
        await ctx.send(view=success('Perks enabled for future events. Use `checkall` to review and synchronize existing members.'))

    @perks.command(name='off')
    @commands.is_owner()
    async def off(self, ctx):
        await self.set_field('enabled', 0)
        await self.wait_for_active()
        await ctx.send(view=success('Perks disabled. Existing roles were left in place.'))

    @commands.command(name='setmsg', hidden=True)
    @commands.is_owner()
    async def setmsg(self, ctx, kind: str, *, text: str):
        kind = kind.lower()
        if kind not in DEFAULT_MESSAGES or not 1 <= len(text) <= 1800:
            return await ctx.send(view=error('Choose boost, unboost or ping and a message of 1–1800 characters.'))
        await self.set_field(kind + '_message', text)
        await ctx.send(view=success(f'Updated the **{kind}** message.'))

    @commands.command(name='viewmsg', hidden=True)
    @commands.is_owner()
    async def viewmsg(self, ctx):
        cfg = await self.config()
        text = '\n\n'.join(f'**{kind.title()}:** {cfg[kind + "_message"][:1000]}' for kind in DEFAULT_MESSAGES)
        try:
            await ctx.author.send(view=box(ui.TextDisplay('### Perks Messages\n' + text)), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send the messages by DM.'))
        await ctx.send(view=success('Perks messages sent by DM.'))

    @commands.command(name='fixuser', hidden=True)
    @commands.is_owner()
    async def fixuser(self, ctx, user: discord.User):
        cfg = await self.config()
        if not cfg['enabled']:
            return await ctx.send(view=error('Enable perks first.'))
        async with self.lock_for(user.id):
            ok, found = await self.reconcile(cfg, user.id)
        await ctx.send(view=success('Perks roles synchronized.') if ok and found else error('Could not synchronize that target member.'))

    @commands.command(name='checkall', hidden=True)
    @commands.guild_only()
    @commands.is_owner()
    async def checkall(self, ctx):
        cfg = await self.config()
        guilds = await self.configured(cfg) if cfg['enabled'] else None
        if not guilds:
            return await ctx.send(view=error('Enable and configure perks first.'))
        target = guilds[1]
        try:
            if not target.chunked:
                await target.chunk(cache=True)
        except (discord.DiscordException, asyncio.TimeoutError):
            return await ctx.send(view=error('Could not load target members.'))
        ids = [member.id for member in target.members if not member.bot]
        started = False
        async def confirm(interaction):
            nonlocal started
            if started or self.reconciling or not await self.bot.is_owner(interaction.user):
                return await interaction.response.send_message('This action is unavailable or already running.', ephemeral=True)
            started = self.reconciling = True
            try:
                await interaction.response.defer()
                updated = failed = 0
                for user_id in ids:
                    current = await self.config()
                    if not current['enabled'] or any(current[key] != cfg[key] for key in ('source_id', 'target_id', 'discord_role', 'custom_role', 'access_role', 'denied_role')):
                        break
                    async with self.lock_for(user_id):
                        ok, found = await self.reconcile(cfg, user_id)
                    updated += bool(ok and found)
                    failed += not ok
                await interaction.followup.send(view=success(f'Synchronized **{updated}** members · **{failed}** errors.'), ephemeral=True)
            finally:
                self.reconciling = False
        await send_confirm(ctx, f'Synchronize access roles for up to {len(ids)} members of {discord.utils.escape_mentions(target.name)}?', 'Confirm Sync', confirm)


async def setup(bot):
    await bot.add_cog(Perks(bot))
