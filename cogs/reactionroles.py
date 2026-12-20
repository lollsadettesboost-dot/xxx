"""Assign server roles when members react to a configured message."""
import discord
from discord.ext import commands

from utils import db
from utils.ui import error, success


def emoji_key(emoji):
    """Use an emoji's stable ID for custom emoji and its text for Unicode."""
    return str(emoji.id) if emoji.id else emoji.name


class ReactionRoles(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        await db.conn.execute('''CREATE TABLE IF NOT EXISTS reaction_roles (
            guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, emoji TEXT NOT NULL,
            role_id INTEGER NOT NULL, PRIMARY KEY (guild_id, message_id, emoji))''')
        await db.conn.commit()

    @commands.command(name='reactionrole', extras={'perm': 'Manage Roles', 'usage': 'reactionrole <message id> <emoji> <role>'})
    @commands.guild_only()
    @commands.has_permissions(manage_roles=True)
    @commands.bot_has_permissions(manage_roles=True)
    async def reactionrole(self, ctx, message_id: int, emoji: str, role: discord.Role):
        """Configure a reaction that gives or removes a role."""
        me = ctx.guild.me
        if role.is_default() or role.managed or role >= me.top_role:
            return await ctx.send(view=error('I cannot assign that role.'))
        if ctx.author.id != ctx.guild.owner_id and role >= ctx.author.top_role:
            return await ctx.send(view=error('That role must be below your highest role.'))
        parsed = discord.PartialEmoji.from_str(emoji)
        if not parsed.name:
            return await ctx.send(view=error('Please provide a valid emoji.'))
        try:
            message = await ctx.channel.fetch_message(message_id)
            await message.add_reaction(parsed)
        except (discord.HTTPException, ValueError):
            return await ctx.send(view=error('I could not find the message or add that reaction.'))
        await db.execute('''INSERT INTO reaction_roles (guild_id, message_id, emoji, role_id)
            VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, message_id, emoji)
            DO UPDATE SET role_id=excluded.role_id''', ctx.guild.id, message.id, emoji_key(parsed), role.id)
        await ctx.send(view=success(f'Reaction role set: {parsed} → **{role.name}**'))

    async def _handle_reaction(self, payload, adding):
        if not payload.guild_id or (self.bot.user and payload.user_id == self.bot.user.id):
            return
        row = await db.fetchone('SELECT role_id FROM reaction_roles WHERE guild_id=? AND message_id=? AND emoji=?',
                                payload.guild_id, payload.message_id, emoji_key(payload.emoji))
        if not row:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        role = guild.get_role(row[0])
        me = guild.me
        if not role or not me or not me.guild_permissions.manage_roles or role.managed or role >= me.top_role:
            return
        member = getattr(payload, 'member', None) or guild.get_member(payload.user_id)
        if not member:
            try:
                member = await guild.fetch_member(payload.user_id)
            except discord.HTTPException:
                return
        if member.bot:
            return
        try:
            if adding:
                await member.add_roles(role, reason='Reaction role')
            else:
                await member.remove_roles(role, reason='Reaction role')
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        await self._handle_reaction(payload, True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload):
        await self._handle_reaction(payload, False)


async def setup(bot):
    await bot.add_cog(ReactionRoles(bot))
