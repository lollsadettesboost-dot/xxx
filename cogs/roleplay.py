import aiohttp
import discord
from discord import ui
from discord.ext import commands
from utils.ui import error, ACCENT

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
    "kiss": ("{a} kisses {t}", "{a} wants a kiss"), "laugh": ("{a} laughs at {t}", "{a} laughs"),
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
        a = f"**{ctx.author.display_name}**"
        text = (ACTIONS[name][0].format(a=a, t=f"**{target.display_name}**") if target and target != ctx.author else ACTIONS[name][1].format(a=a))
        v = ui.LayoutView(timeout=None)
        v.add_item(ui.Container(ui.TextDisplay(text + "!"), ui.MediaGallery(discord.MediaGalleryItem(media=url)), accent_colour=ACCENT))
        await ctx.send(view=v)


async def setup(bot):
    await bot.add_cog(Roleplay(bot))


async def teardown(bot):
    for name in ACTIONS:
        bot.remove_command(name)
