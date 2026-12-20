"""Message tools and moderation shortcuts."""
import asyncio
import fcntl
import json
import logging
import os

import aiosqlite
import discord
from discord import ui
from discord.ext import commands

from utils.components import send_confirm
from utils import db
from utils.ui import WHITE, box, error, success

MASSDM_DELAY = 1.1


class Messaging(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.massdm_conn = None
        self.massdm_lock = asyncio.Lock()
        self.massdm_workers = {}
        self.massdm_resumer = None

    async def cog_load(self):
        self.massdm_conn = await aiosqlite.connect(db.DB_PATH)
        await self.massdm_conn.executescript('''
            CREATE TABLE IF NOT EXISTS massdm_jobs (
                guild_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, guild_name TEXT NOT NULL,
                message TEXT NOT NULL, status TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS massdm_targets (
                guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, position INTEGER NOT NULL,
                status TEXT NOT NULL, PRIMARY KEY (guild_id, user_id));
        ''')
        await self.massdm_conn.commit()
        self.massdm_resumer = asyncio.create_task(self.resume_massdm())

    async def cog_unload(self):
        tasks = [task for task in [self.massdm_resumer, *self.massdm_workers.values()] if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.massdm_conn:
            await self.massdm_conn.close()

    def start_massdm_worker(self, guild_id):
        previous = self.massdm_workers.get(guild_id)
        if previous and not previous.done():
            return
        task = asyncio.create_task(self.run_massdm(guild_id))
        self.massdm_workers[guild_id] = task

    async def resume_massdm(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                async with self.massdm_lock:
                    async with self.massdm_conn.execute("SELECT guild_id FROM massdm_jobs WHERE status='active'") as cursor:
                        jobs = await cursor.fetchall()
                for (guild_id,) in jobs:
                    self.start_massdm_worker(guild_id)
            except (aiosqlite.Error, OSError):
                logging.exception('Could not resume mass DMs')
            await asyncio.sleep(30)

    async def create_massdm(self, guild, channel_id, text, targets):
        os.makedirs('data', exist_ok=True)
        fd = os.open(f'data/.massdm-{int(guild.id)}.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            async with self.massdm_lock:
                await self.massdm_conn.execute('BEGIN IMMEDIATE')
                try:
                    async with self.massdm_conn.execute('SELECT status FROM massdm_jobs WHERE guild_id=?', (guild.id,)) as cursor:
                        existing = await cursor.fetchone()
                    if existing and existing[0] == 'active':
                        await self.massdm_conn.rollback()
                        return False
                    await self.massdm_conn.execute('DELETE FROM massdm_targets WHERE guild_id=?', (guild.id,))
                    await self.massdm_conn.execute('INSERT OR REPLACE INTO massdm_jobs VALUES (?,?,?,?,?)',
                                                   (guild.id, channel_id, guild.name[:100], text[:1800], 'active'))
                    ids = list(dict.fromkeys(member.id for member in targets))
                    await self.massdm_conn.executemany('INSERT INTO massdm_targets VALUES (?,?,?,?)',
                                                       [(guild.id, uid, index, 'queued') for index, uid in enumerate(ids)])
                    await self.massdm_conn.commit()
                except BaseException:
                    await self.massdm_conn.rollback()
                    raise
        finally:
            os.close(fd)
        self.start_massdm_worker(guild.id)
        return True

    async def run_massdm(self, guild_id):
        """Resume a confirmed job; never repeat a send with an unknown outcome."""
        os.makedirs('data', exist_ok=True)
        fd = os.open(f'data/.massdm-{int(guild_id)}.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            async with self.massdm_lock:
                await self.massdm_conn.execute("UPDATE massdm_targets SET status='unknown' WHERE guild_id=? AND status='sending'", (guild_id,))
                await self.massdm_conn.commit()
            while True:
                async with self.massdm_lock:
                    async with self.massdm_conn.execute('SELECT channel_id,guild_name,message,status FROM massdm_jobs WHERE guild_id=?', (guild_id,)) as cursor:
                        job = await cursor.fetchone()
                    if not job or job[3] != 'active':
                        return
                    async with self.massdm_conn.execute("SELECT user_id FROM massdm_targets WHERE guild_id=? AND status='queued' ORDER BY position LIMIT 1", (guild_id,)) as cursor:
                        target = await cursor.fetchone()
                    if not target:
                        async with self.massdm_conn.execute('SELECT status,COUNT(*) FROM massdm_targets WHERE guild_id=? GROUP BY status', (guild_id,)) as cursor:
                            counts = dict(await cursor.fetchall())
                        await self.massdm_conn.execute("UPDATE massdm_jobs SET status='completed',message='' WHERE guild_id=?", (guild_id,))
                        await self.massdm_conn.commit()
                        break
                    user_id = target[0]
                    await self.massdm_conn.execute("UPDATE massdm_targets SET status='sending' WHERE guild_id=? AND user_id=?", (guild_id, user_id))
                    await self.massdm_conn.commit()
                status = 'unknown'
                try:
                    user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
                    await user.send(f'Message from **{discord.utils.escape_markdown(job[1])}**:\n{job[2]}',
                                    allowed_mentions=discord.AllowedMentions.none())
                    status = 'sent'
                except (discord.Forbidden, discord.NotFound):
                    status = 'failed'
                except (discord.HTTPException, asyncio.TimeoutError, OSError):
                    logging.warning('Mass DM delivery could not be confirmed for a user in guild %s', guild_id)
                async with self.massdm_lock:
                    await self.massdm_conn.execute('UPDATE massdm_targets SET status=? WHERE guild_id=? AND user_id=?', (status, guild_id, user_id))
                    await self.massdm_conn.commit()
                await asyncio.sleep(MASSDM_DELAY)
            channel = self.bot.get_channel(job[0])
            if channel:
                try:
                    await channel.send(view=success(f'Mass DM complete: **{counts.get("sent", 0)}** sent, '
                                                    f'**{counts.get("failed", 0)}** failed, '
                                                    f'**{counts.get("unknown", 0)}** unconfirmed.'),
                                       allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass
        except Exception:
            logging.exception('Mass DM job stopped for guild %s; it can resume later', guild_id)
        finally:
            os.close(fd)

    @commands.command(name='say', extras={'perm': 'Manage Messages', 'usage': 'say <text>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True)
    async def say(self, ctx, *, text: str):
        """Send a message as the bot."""
        try:
            await ctx.message.delete()
            await ctx.send(text[:2000], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await ctx.send(view=error('I could not send that message.'))

    @commands.command(name='announce', extras={'perm': 'Manage Messages', 'usage': 'announce <channel> <text>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def announce(self, ctx, channel: discord.TextChannel, *, text: str):
        """Send an announcement in a channel."""
        if not channel.permissions_for(ctx.author).view_channel:
            return await ctx.send(view=error('You cannot view that channel.'))
        try:
            await channel.send(view=box(ui.TextDisplay(text[:3500])), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send the announcement.'))
        await ctx.send(view=success(f'Announced in {channel.mention}.'))

    @commands.command(name='say2', extras={'perm': 'Manage Messages', 'usage': 'say2 <channel> <text>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def say2(self, ctx, channel: discord.TextChannel, *, text: str):
        """Send text in another channel."""
        if not channel.permissions_for(ctx.author).view_channel:
            return await ctx.send(view=error('You cannot view that channel.'))
        try:
            await channel.send(text[:2000], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send the message.'))
        if channel.id != ctx.channel.id:
            await ctx.send(view=success(f'Message sent in {channel.mention}.'))

    @commands.command(name='dm', extras={'perm': 'Administrator', 'usage': 'dm <user> <text>'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def dm(self, ctx, user: discord.User, *, text: str):
        """Send a server message to a user by DM."""
        try:
            await user.send(f'Message from **{discord.utils.escape_markdown(ctx.guild.name)}**:\n{text[:1800]}',
                            allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not send that DM.'))
        await ctx.send(view=success(f'DM sent to **{discord.utils.escape_markdown(user.display_name)}**.'))

    @commands.command(name='massdm', extras={'perm': 'Administrator', 'usage': 'massdm <role> <text>'})
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def massdm(self, ctx, role: discord.Role, *, text: str):
        """Confirm before sending a server message to members of a role."""
        try:
            if not ctx.guild.chunked:
                await ctx.guild.chunk(cache=True)
        except (discord.DiscordException, TimeoutError):
            return await ctx.send(view=error('I could not load the member list.'))
        targets = [member for member in role.members if not member.bot]
        if not targets:
            return await ctx.send(view=error('No eligible members have that role.'))
        preview = discord.utils.escape_markdown(text[:200])
        started = False

        async def confirm(interaction):
            nonlocal started
            if not interaction.user.guild_permissions.administrator:
                return await interaction.response.send_message('Administrator permission is required.', ephemeral=True)
            if started:
                return await interaction.response.send_message('This request is already running.', ephemeral=True)
            started = True
            await interaction.response.defer()
            created = await self.create_massdm(ctx.guild, ctx.channel.id, text, targets)
            if not created:
                return await interaction.followup.send(view=error('A mass DM is already running in this server.'), ephemeral=True)
            await interaction.followup.send(view=success(f'Mass DM started for **{len(targets)}** members. Use `massdmstop` to stop it.'), ephemeral=True)
            try:
                await interaction.message.delete()
            except discord.HTTPException:
                pass

        await send_confirm(ctx, f'Send a DM to **{len(targets)}** members with **{discord.utils.escape_markdown(role.name)}**?\n> {preview}',
                           'Send', confirm)

    @commands.command(name='massdmstop')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def massdm_stop(self, ctx):
        """Stop a running mass DM after any current send."""
        async with self.massdm_lock:
            cursor = await self.massdm_conn.execute("UPDATE massdm_jobs SET status='cancelled',message='' WHERE guild_id=? AND status='active'", (ctx.guild.id,))
            await self.massdm_conn.commit()
        await ctx.send(view=success('Mass DM stopped.' if cursor.rowcount else 'No mass DM is running.'))

    @commands.command(name='createembed', extras={'usage': 'createembed <title> | <description>'})
    async def createembed(self, ctx, *, text: str):
        """Create a simple embed from a title and optional description."""
        parts = [part.strip() for part in text.split('|', 1)]
        if not parts[0]:
            return await ctx.send(view=error('Enter an embed title.'))
        embed = discord.Embed(title=parts[0][:256], description=parts[1][:4096] if len(parts) > 1 else None, color=WHITE)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name='copyembed', extras={'usage': 'copyembed <message id>'})
    async def copyembed(self, ctx, message_id: int):
        """Show the JSON of an embed in the current channel."""
        try:
            message = await ctx.channel.fetch_message(message_id)
        except discord.HTTPException:
            return await ctx.send(view=error('Message not found.'))
        if not message.embeds:
            return await ctx.send(view=error('That message has no embed.'))
        contents = json.dumps(message.embeds[0].to_dict(), ensure_ascii=False, indent=2).replace('```', '`\u200b``')[:3400]
        await ctx.send(view=box(ui.TextDisplay(f'```json\n{contents}\n```')), allowed_mentions=discord.AllowedMentions.none())

    async def fetch_message(self, ctx, message_id):
        try:
            return await ctx.channel.fetch_message(message_id)
        except discord.HTTPException:
            await ctx.send(view=error('Message not found.'))
            return None

    @commands.command(name='react', extras={'perm': 'Manage Messages', 'usage': 'react <message id> <emoji>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(add_reactions=True, read_message_history=True)
    async def react(self, ctx, message_id: int, emoji: str):
        """Add a reaction to a message."""
        message = await self.fetch_message(ctx, message_id)
        if message:
            try:
                await message.add_reaction(emoji)
            except discord.HTTPException:
                return await ctx.send(view=error('I could not add that reaction.'))
            await ctx.send(view=success('Reaction added.'))

    @commands.command(name='unreact', aliases=['clearreactions'], extras={'perm': 'Manage Messages', 'usage': 'unreact <message id>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def unreact(self, ctx, message_id: int):
        """Clear reactions from a message."""
        message = await self.fetch_message(ctx, message_id)
        if message:
            try:
                await message.clear_reactions()
            except discord.HTTPException:
                return await ctx.send(view=error('I could not clear those reactions.'))
            await ctx.send(view=success('Reactions cleared.'))

    async def last_bot_message(self, ctx):
        try:
            async for message in ctx.channel.history(limit=20):
                if message.author.id == self.bot.user.id:
                    return message
        except discord.HTTPException:
            return None
        return None

    @commands.command(name='editbot', extras={'perm': 'Manage Messages', 'usage': 'editbot <text>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def editbot(self, ctx, *, text: str):
        """Edit the bot's most recent message in this channel."""
        target = await self.last_bot_message(ctx)
        if not target:
            return await ctx.send(view=error('No recent bot message found.'))
        try:
            if target.flags.components_v2:
                await target.edit(view=box(ui.TextDisplay(text[:2000])), allowed_mentions=discord.AllowedMentions.none())
            else:
                await target.edit(content=text[:2000], allowed_mentions=discord.AllowedMentions.none())
            await ctx.message.delete()
        except discord.HTTPException:
            await ctx.send(view=error('I could not edit that message.'))

    @commands.command(name='deletebot', extras={'perm': 'Manage Messages'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def deletebot(self, ctx):
        """Delete the bot's most recent message in this channel."""
        target = await self.last_bot_message(ctx)
        if not target:
            return await ctx.send(view=error('No recent bot message found.'))
        try:
            await target.delete()
            await ctx.message.delete()
        except discord.HTTPException:
            await ctx.send(view=error('I could not delete that message.'))

    @commands.command(name='pinmessage', extras={'perm': 'Manage Messages', 'usage': 'pinmessage <message id>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def pin(self, ctx, message_id: int):
        """Pin a message in this channel."""
        message = await self.fetch_message(ctx, message_id)
        if message:
            try:
                await message.pin(reason=f'Requested by {ctx.author}')
            except discord.HTTPException:
                return await ctx.send(view=error('I could not pin that message.'))
            await ctx.send(view=success('Message pinned.'))

    @commands.command(name='unpin', extras={'perm': 'Manage Messages', 'usage': 'unpin <message id>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    @commands.bot_has_permissions(manage_messages=True, read_message_history=True)
    async def unpin(self, ctx, message_id: int):
        """Unpin a message in this channel."""
        message = await self.fetch_message(ctx, message_id)
        if message:
            try:
                await message.unpin(reason=f'Requested by {ctx.author}')
            except discord.HTTPException:
                return await ctx.send(view=error('I could not unpin that message.'))
            await ctx.send(view=success('Message unpinned.'))

    @commands.command(name='pins')
    @commands.guild_only()
    @commands.bot_has_permissions(read_message_history=True)
    async def pins(self, ctx):
        """Count pinned messages in this channel."""
        try:
            count = sum([1 async for _ in ctx.channel.pins(limit=None)])
        except discord.HTTPException:
            return await ctx.send(view=error('I could not read the pinned messages.'))
        await ctx.send(view=box(ui.TextDisplay(f'**{count}** pinned messages in this channel.')))

    @commands.command(name='movepin', extras={'perm': 'Manage Messages', 'usage': 'movepin <message id> <channel>'})
    @commands.guild_only()
    @commands.has_permissions(manage_messages=True)
    async def movepin(self, ctx, message_id: int, channel: discord.TextChannel):
        """Copy a message and its embeds to another channel."""
        if not channel.permissions_for(ctx.author).view_channel:
            return await ctx.send(view=error('You cannot view that channel.'))
        message = await self.fetch_message(ctx, message_id)
        if not message:
            return
        try:
            await channel.send(content=f'Moved from {ctx.channel.mention}:\n{message.content}'[:2000],
                               embeds=message.embeds[:10], allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.send(view=error('I could not copy that message.'))
        await ctx.send(view=success(f'Message copied to {channel.mention}.'))


async def setup(bot):
    await bot.add_cog(Messaging(bot))
