import os
import sys
import asyncio

# ---------------------------------------------------------------------------
# Bootstrap (deve girare PRIMA di importare utils/cogs): cartella di lavoro,
# variabili d'ambiente, storage persistente. Pensato per Railway: basta TOKEN.
# ---------------------------------------------------------------------------
os.chdir(os.path.dirname(os.path.abspath(__file__)))  # i percorsi relativi (cogs/, data/, assets/) funzionano da qualunque cwd

import base64
import shutil
import logging
from logging.handlers import RotatingFileHandler
from dotenv import load_dotenv

load_dotenv()  # in locale legge .env; su Railway le Variables sono gia' nell'ambiente
try:
    sys.stdout.reconfigure(line_buffering=True)  # i log compaiono subito nella dashboard di Railway
except Exception:
    pass


def get_token() -> str:
    """Accetta TOKEN (consigliato) oppure DISCORD_TOKEN. Toglie spazi/virgolette incollati per errore."""
    for key in ("TOKEN", "DISCORD_TOKEN", "BOT_TOKEN"):
        value = (os.getenv(key) or "").strip().strip("\"'")
        if value:
            return value
    sys.exit("[config] Manca il token del bot. Aggiungi la variabile TOKEN (Railway -> Variables).")


def setup_persistent_storage():
    """Se su Railway c'e' un Volume, 'data/' e 'logs/' diventano link al volume.

    Cosi' database, emoji.json ecc. sopravvivono ai redeploy senza toccare il resto del codice.
    Senza volume il bot funziona lo stesso, ma i dati si azzerano a ogni deploy.
    """
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if not volume:
        return
    for name in ("data", "logs"):
        try:
            target = os.path.join(volume, name)
            os.makedirs(target, exist_ok=True)
            if os.path.islink(name):
                if os.path.realpath(name) == os.path.realpath(target):
                    continue
                os.unlink(name)
            elif os.path.isdir(name):  # eventuali file inclusi nel repo (es. data/memes): copiali senza sovrascrivere
                shutil.copytree(name, target, dirs_exist_ok=True,
                                copy_function=lambda s, d: None if os.path.exists(d) else shutil.copy2(s, d))
                shutil.rmtree(name)
            os.symlink(target, name, target_is_directory=True)
        except Exception as e:
            print(f"[storage] impossibile usare il volume per '{name}': {e!r}")
    print(f"[storage] dati salvati nel volume: {volume}")


def default_invite_url(token: str):
    """L'ID del bot e' codificato nella prima parte del token: ricostruisce il link d'invito."""
    try:
        part = token.split(".")[0]
        client_id = int(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode())
        return f"https://discord.com/oauth2/authorize?client_id={client_id}&permissions=8&scope=bot"
    except Exception:
        return None


TOKEN = get_token()
setup_persistent_storage()
if not os.getenv("INVITE_URL"):  # il pulsante "Invite Me" funziona anche senza configurarlo
    _invite = default_invite_url(TOKEN)
    if _invite:
        os.environ["INVITE_URL"] = _invite

import discord  # noqa: E402
from discord.ext import commands  # noqa: E402
from utils import db  # noqa: E402
from utils import banners  # noqa: E402
from utils.mobile_presence import enable_mobile_presence  # noqa: E402
from utils.branding import update_identity  # noqa: E402
from utils.commandroutes import source_route  # noqa: E402
from utils.maintenance import deliver_results, execute_maintenance  # noqa: E402
from utils.postgres_preferences import synchronize as synchronize_preferences  # noqa: E402
from utils.video_store import StoreUnavailable  # noqa: E402
banners.install()  # setup panel banners ko apne aap attach karta hai

DEFAULT_PREFIX = os.getenv("DEFAULT_PREFIX") or ","


async def get_prefix(bot, message):
    prefixes = [DEFAULT_PREFIX]
    if message.guild:
        prefixes = [await db.get_prefix(message.guild.id) or DEFAULT_PREFIX]
    row = await db.fetchone("SELECT prefix FROM user_prefixes WHERE user_id=?", message.author.id)
    if row:  # "prefix self" wala personal prefix
        prefixes.append(row[0])
    return commands.when_mentioned_or(*prefixes)(bot, message)


class Liability(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        owners = {int(x) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().isdigit()}
        super().__init__(
            command_prefix=get_prefix,
            intents=intents,
            help_command=None,
            case_insensitive=True,
            strip_after_prefix=True,  # ", help" bhi chalega
            enable_debug_events=True,  # capture reads raw received message events without losing new component types
            owner_ids=owners or None,
            status=discord.Status.online,
            activity=None,
        )
        enable_mobile_presence(self)
        self._seen_message_ids = {}
        self._maintenance_delivery_lock = asyncio.Lock()

    async def on_message(self, message):
        if message.author.bot:
            return
        if message.id in self._seen_message_ids:
            return
        self._seen_message_ids[message.id] = None
        if len(self._seen_message_ids) > 4096:
            self._seen_message_ids.pop(next(iter(self._seen_message_ids)))
        await super().on_message(message)

    async def process_commands(self, message):
        if message.author.bot:
            return
        ctx = await self.get_context(message)
        if ctx.command:
            route = source_route(ctx.invoked_with, ctx.view.buffer[ctx.view.index:])
            if route:
                ctx.command = self.get_command(route) or ctx.command
        custom = self.get_cog("CustomCommands")
        if ctx.prefix and not ctx.command and message.guild and custom and await custom.process(ctx):
            return
        await self.invoke(ctx)

    async def setup_hook(self):
        await db.init()
        for file in sorted(os.listdir("cogs")):
            if file.endswith(".py") and not file.startswith("_"):
                await self.load_extension(f"cogs.{file[:-3]}")
                print(f"[cog] loaded {file}")
        await synchronize_preferences(self)
        if scraper := self.get_cog('VideoScraper'):
            try:
                await scraper.store.initialize()
            except StoreUnavailable:
                logging.warning('Video scraper storage unavailable; it will retry when used.')
        self.tree.clear_commands(guild=None)
        await self.tree.sync()
        print("[slash] removed global application commands")

    async def close(self):
        try:
            await super().close()
        finally:
            if db.conn:  # DB band na ho to shutdown ke baad process atak jata hai
                conn = db.conn
                await conn.close()
                db.conn = None
            db.release_use_lock()

    async def on_ready(self):
        print(f"Bot connected ({self.user.id}) | {len(self.guilds)} servers")
        await self.change_presence(status=discord.Status.online, activity=None)
        await update_identity(self)
        async with self._maintenance_delivery_lock:
            await deliver_results(self)


def setup_logging():
    os.makedirs("logs", exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    console = logging.StreamHandler(sys.stdout)  # stdout, cosi' Railway non marca tutto come errore
    console.setFormatter(fmt)
    file_handler = RotatingFileHandler("logs/bot.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    file_handler.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[console, file_handler], force=True)


if __name__ == "__main__":
    setup_logging()
    bot = Liability()
    try:
        bot.run(TOKEN, log_handler=None)  # il logging e' gia' configurato sopra
    except discord.LoginFailure:
        sys.exit("[config] Token non valido. Controlla la variabile TOKEN (Developer Portal -> Bot -> Reset Token).")
    except discord.PrivilegedIntentsRequired:
        sys.exit("[config] Attiva 'Server Members Intent' e 'Message Content Intent' "
                 "(Developer Portal -> Bot -> Privileged Gateway Intents), poi rifai il deploy.")
    if getattr(bot, "maintenance_request", None):
        try:
            execute_maintenance(bot.maintenance_request)
        except Exception:
            logging.exception('Maintenance could not be completed')
        finally:
            os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
    if getattr(bot, "restart_requested", False):  # dev restart
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
