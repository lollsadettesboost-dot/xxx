import aiohttp
import discord
from discord.ext import commands
from types import SimpleNamespace
from utils import emojis
from utils.ui import error
from utils.roleplay_response import prepare_counts, response_view

API = "https://api.otakugifs.xyz/gif?reaction={}"
# action: (target ke saath, akele) — {a} = author, {t} = target
ACTIONS = {
    "airkiss": ("{a} blows a kiss to {t}", "{a} blows a kiss"), "angrystare": ("{a} stares angrily at {t}", "{a} stares angrily"),
    "bite": ("{a} bites {t}", "{a} bites"), "bleh": ("{a} sticks their tongue out at {t}", "{a} goes bleh"),
    "brofist": ("{a} brofists {t}", "{a} wants a brofist"), "celebrate": ("{a} celebrates with {t}", "{a} celebrates"),
    "cheers": ("{a} cheers with {t}", "{a} says cheers"), "clap": ("{a} claps for {t}", "{a} claps"),
    "confused": ("{a} is confused by {t}", "{a} is confused"), "cool": ("{a} thinks {t} is cool", "{a} is feeling cool"),
    "cry": ("{a} cries because of {t}", "{a} cries"), "cuddle": ("{a} cuddles {t}", "{a} wants cuddles"),
    "dance": ("{a} dances with {t}", "{a} dances"), "drool": ("{a} drools over {t}", "{a} drools"),
    "evillaugh": ("{a} laughs evilly at {t}", "{a} laughs evilly"), "facepalm": ("{a} facepalms at {t}", "{a} facepalms"),
    "handhold": ("{a} holds {t}'s hand", "{a} wants to hold hands"), "happy": ("{a} is happy with {t}", "{a} is happy"),
    "headbang": ("{a} headbangs with {t}", "{a} headbangs"), "hug": ("{a} hugs {t}", "{a} wants a hug"),
    "kiss": ("{a} kissed {t}", "{a} wants a kiss"), "laugh": ("{a} laughs at {t}", "{a} laughs"),
    "lick": ("{a} licks {t}", "{a} licks"), "love": ("{a} loves {t}", "{a} is feeling the love"),
    "mad": ("{a} is mad at {t}", "{a} is mad"), "nervous": ("{a} is nervous around {t}", "{a} is nervous"),
    "nom": ("{a} noms {t}", "{a} noms"), "nuzzle": ("{a} nuzzles {t}", "{a} nuzzles"),
    "nyah": ("{a} nyahs at {t}", "{a} goes nyah"), "pat": ("{a} pats {t}", "{a} wants pats"),
    "peek": ("{a} peeks at {t}", "{a} peeks"), "pinch": ("{a} pinches {t}", "{a} pinches"),
    "poke": ("{a} pokes {t}", "{a} pokes"), "pout": ("{a} pouts at {t}", "{a} pouts"),
    "punch": ("{a} punches {t}", "{a} punches the air"), "sad": ("{a} is sad because of {t}", "{a} is sad"),
    "scared": ("{a} is scared of {t}", "{a} is scared"), "shout": ("{a} shouts at {t}", "{a} shouts"),
    "shrug": ("{a} shrugs at {t}", "{a} shrugs"), "shy": ("{a} is shy around {t}", "{a} is feeling shy"),
    "sigh": ("{a} sighs at {t}", "{a} sighs"), "sip": ("{a} sips tea while looking at {t}", "{a} sips"),
    "slap": ("{a} slaps {t}", "{a} slaps the air"), "sleep": ("{a} falls asleep on {t}", "{a} is sleeping"),
    "slowclap": ("{a} slow claps for {t}", "{a} slow claps"), "smack": ("{a} smacks {t}", "{a} smacks"),
    "smile": ("{a} smiles at {t}", "{a} smiles"), "sneeze": ("{a} sneezes on {t}", "{a} sneezes"),
    "sorry": ("{a} says sorry to {t}", "{a} is sorry"), "stare": ("{a} stares at {t}", "{a} stares"),
    "surprised": ("{a} is surprised by {t}", "{a} is surprised"), "sweat": ("{a} sweats because of {t}", "{a} sweats"),
    "thumbsup": ("{a} gives {t} a thumbs up", "{a} gives a thumbs up"), "tickle": ("{a} tickles {t}", "{a} wants to tickle someone"),
    "tired": ("{a} is tired of {t}", "{a} is tired"), "wave": ("{a} waves at {t}", "{a} waves"),
    "wink": ("{a} winks at {t}", "{a} winks"), "woah": ("{a} is amazed by {t}", "{a} goes woah"),
    "yawn": ("{a} yawns at {t}", "{a} yawns"), "yay": ("{a} cheers yay with {t}", "{a} goes yay"),
}


class Roleplay(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.session = None
        for name in ACTIONS:  # har action ka alag command
            self._make(name)

    async def cog_load(self):
        await prepare_counts()
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))

    async def cog_unload(self):
        if self.session:
            await self.session.close()

    def _make(self, name):
        async def cmd(ctx, *, target: discord.Member = None):
            await self.act(ctx, name, target)
        c = commands.Command(cmd, name=name, help=f"{name.title()} roleplay action with a GIF.",
                             extras={"perm": "None", "usage": f"{name} [@user]"})
        self.bot.add_command(c)

    async def act(self, ctx, name, target):
        try:
            async with self.session.get(API.format(name)) as r:
                url = (await r.json(content_type=None)).get("url")
        except Exception:
            url = None
        if not url:
            return await ctx.send(view=error("Couldn't fetch a GIF right now, try again."))
        a = f"**{discord.utils.escape_markdown(ctx.author.display_name)}**"
        text = (ACTIONS[name][0].format(a=a, t=f"**{discord.utils.escape_markdown(target.display_name)}**") if target and target != ctx.author else ACTIONS[name][1].format(a=a))
        v = await response_view(ctx, name, target, text + "!", url)
        await ctx.send(view=v, allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        if interaction.type != discord.InteractionType.component or not interaction.guild:
            return
        custom_id = (interaction.data or {}).get('custom_id', '')
        if not custom_id.startswith('rpback:'):
            return
        try:
            _, guild_id, name, actor_id, target_id = custom_id.split(':')
            guild_id, actor_id, target_id = int(guild_id), int(actor_id), int(target_id)
            from utils.roleplay_actions import GIF_ACTIONS, TEXT_ACTIONS
            if (guild_id != interaction.guild.id or not 0 < actor_id <= 2**63 - 1 or not 0 < target_id <= 2**63 - 1 or
                    name not in {*ACTIONS, *GIF_ACTIONS, *TEXT_ACTIONS, 'sex', 'fuck'}):
                raise ValueError
        except (TypeError, ValueError):
            return await interaction.response.send_message('This interaction is unavailable.', ephemeral=True)
        if interaction.user.id != target_id:
            return await interaction.response.send_message(
                view=error(f'<@{interaction.user.id}> · Only <@{target_id}> can use these buttons. '
                           'Run the command to get your own.', emoji=emojis.UI_ROLEPLAY_DENIED),
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
            )
        await interaction.response.defer()
        member = interaction.guild.get_member(actor_id)
        if not member:
            try:
                member = await interaction.guild.fetch_member(actor_id)
            except (discord.HTTPException, AttributeError):
                return await interaction.followup.send('The original member is no longer available.', ephemeral=True)
        ctx = SimpleNamespace(author=interaction.user, guild=interaction.guild, channel=interaction.channel,
                              send=interaction.followup.send)
        if name in ACTIONS:
            await self.act(ctx, name, member)
        elif source := self.bot.get_cog('SourceRoleplay'):
            await source.action(ctx, name, member)
        else:
            await interaction.followup.send('This interaction is unavailable.', ephemeral=True)


async def setup(bot):
    await bot.add_cog(Roleplay(bot))


async def teardown(bot):
    for name in ACTIONS:
        bot.remove_command(name)
