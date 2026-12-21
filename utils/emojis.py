# Apne custom emojis yahan daalo, format: "<:name:id>" ya "<a:name:id>"
# Abhi normal unicode placeholders hain, bot bina emojis ke bhi chalega.
TICK = "✅"
CROSS = "❌"
WARN = "⚠️"
ARROW = "›"
HELP = "🦉"
# Dedicated interface slots keep the existing bot emoji and owner overrides intact.
UI_MODULES = "🧩"
UI_PREFIX = "⌘"
UI_COMMANDS = "▣"
UI_HELP = "❔"
UI_HOME = "🏠"
UI_GRID = "🔲"
UI_INFORMATION = "ℹ️"
UI_MODERATION = "🔨"
UI_SERVER = "⚙️"
UI_UTILITY = "🛠️"
UI_SOCIALS = "💬"
UI_PERMISSIONS = "🔒"
UI_PARAMETERS = "☷"
UI_VM_LOCK = "🔒"
UI_VM_UNLOCK = "🔓"
UI_VM_HIDE = "🙈"
UI_VM_UNHIDE = "👁️"
UI_VM_RENAME = "✏️"
UI_VM_CLAIM = "👑"
UI_VM_INCREASE = "➕"
UI_VM_DECREASE = "➖"
UI_VM_DELETE = "🗑️"
UI_VM_INFO = "ℹ️"
UI_SETUP_USED = "⚠️"
UI_WARNING = "❗"
UI_ALIASES = "▰"
UI_MANIPULATION = "🎨"
UI_MUSIC = "🎵"
UI_VOICE = "🎙️"
UI_ECONOMY = "💰"
UI_FUN = "🎮"
UI_SECURITY = "🛡️"
UI_PREVIOUS = "◀️"
UI_NEXT = "▶️"
UI_EXPAND = "▶️"
UI_COLLAPSE = "🔽"
UI_RETURN = "📋"
UI_ROLEPLAY_BACK = "🤍"
UI_ROLEPLAY_DENIED = "🚫"
UI_CLOSE = "✖️"
UI_BANNER = "🖼️"
UI_USER = "ℹ️"
UI_AVATAR = "👤"
UI_PAGE_JUMP = "▤"
UI_STATS_CARD = "▣"
UI_STATS_OVERVIEW = "▦"
UI_STATS_GRAPH = "▥"
UI_STATS_MEMBERS = "♟"
UI_INFO_USERS = "♟"
UI_INFO_SERVERS = "▣"
UI_INFO_CREATED = "◷"
UI_INFO_LATENCY = "▤"
UI_INFO_LAUNCHED = "◷"
UI_INFO_CLUSTERS = "✣"
UI_INFO_RESTARTED = "↻"
UI_INFO_SUPPORT = "◉"
UI_INFO_WEBSITE = "◎"
UI_ONLINE = "●"
UI_MEMBERS = "○"
UI_BOTS = "▣"
UI_SEPARATOR = " · "
PREMIUM = "💎"
VOTE = "🗳️"
LINK = "🔗"
MUSIC_BULLET = "✿"  # player card ke Author/Duration/Requester ke aage (apna custom emoji daal sakte ho)

CATEGORY = {
    "Security": "🛡️", "Moderation": "🔨", "Logging": "📝", "Automod": "🤖",
    "Greet & Farewell": "🚪", "Leveling": "⭐", "Music": "🎵", "LastFm": "🎧",
    "Giveaways": "🎁", "Voicemaster": "🎙️", "Suggestions": "💡", "Feedback": "💬",
    "Staff": "📋", "Tickets": "🎫", "Automation": "⚙️", "Utility": "🛠️",
    "Autopost": "🖼️", "Selfrole": "👤", "Tracking": "📊", "Roleplay": "📺",
    "LiveLeaderboard": "🏆", "Misc": "❔", "Image & Meme Tools": "🎨",
}

# ---- Music player ke icons (original jaisa look chahiye to apne custom/app emojis daalo: "<:name:id>")
PREV = "⏮️"
PAUSE = "⏸️"
PLAY = "▶️"
NEXT = "⏭️"
RESTART = "🔄"
MORE = "⋯"  # ya custom '•••' emoji
STOP = "✖️"
QUEUE = "📜"
LYRICS = "🎵"
ADD = "➕"
SEARCH = "🔍"
SIMILAR = "🎼"
LIKE = "🤍"
VOLUME = "🔊"
LOOP = "🔁"
SHUFFLE = "🔀"
LIKED = "💟"
HISTORY = "🕘"


# ---- Naye slots (screenshots ke hisaab se) ----
LOADING = "⏳"
TADA = "🎉"
STAR = "⭐"
DDG = "🦆"
EMPTY_STAR = "☆"
FEEDBACK = "📝"  # feedback panel icon (slot: feedback)
# Progress bar ke pieces: [left cap][mid x10][right cap]  (custom emoji set ho to bar emoji se banta hai, nahi to image bar)
BAR_LEFT_FULL = "▰"    # neela, left side gol
BAR_MID_FULL = "▰"     # neela beech ka piece
BAR_MID_EMPTY = "▱"    # safed beech ka piece
BAR_RIGHT_EMPTY = "▱"  # safed, right side gol
BAR_RIGHT_FULL = "▰"   # neela right cap (song poora hone par)


def is_custom(e: str) -> bool:
    return isinstance(e, str) and e.startswith(("<:", "<a:"))


def bar_ready() -> bool:
    return all(is_custom(x) for x in (BAR_LEFT_FULL, BAR_MID_FULL, BAR_MID_EMPTY, BAR_RIGHT_EMPTY))


BAR_MIDS = 10  # 10 pieces: ek line mein poora aata hai (14 wrap ho jaate the)


def bar_state(pos, length, mids=BAR_MIDS):
    """(kitne pieces neele, song poora hua?) - bar tabhi edit hota hai jab yeh badle."""
    frac = 0 if not length else max(0.0, min(pos / length, 1.0))
    return int(mids * frac), frac >= 0.999


def emoji_bar(pos, length, mids=BAR_MIDS):
    """Neela left cap + `mids` pieces. Har piece song ki length/mids ke barabar badhta hai (lamba song = der se)."""
    filled, done = bar_state(pos, length, mids)
    return (BAR_LEFT_FULL + BAR_MID_FULL * filled + BAR_MID_EMPTY * (mids - filled) + (BAR_RIGHT_FULL if done else BAR_RIGHT_EMPTY))


# ---- Custom emoji overrides: data/emojis.json (command `emojis sync` / `emojis add` banata hai) ----
import json as _json

_PATH = "data/emojis.json"
_ATTRS = {
    "tick": "TICK", "cross": "CROSS", "warn": "WARN", "arrow": "ARROW", "help": "HELP", "premium": "PREMIUM", "vote": "VOTE", "link": "LINK",
    "bullet": "MUSIC_BULLET", "loading": "LOADING", "tada": "TADA", "star": "STAR", "feedback": "FEEDBACK", "duck": "DDG",
    "prev": "PREV", "pause": "PAUSE", "play": "PLAY", "next": "NEXT", "restart": "RESTART", "more": "MORE", "stop": "STOP", "queue": "QUEUE",
    "lyrics": "LYRICS", "add": "ADD", "search": "SEARCH", "similar": "SIMILAR", "like": "LIKE", "liked": "LIKED", "volume": "VOLUME",
    "loop": "LOOP", "shuffle": "SHUFFLE", "history": "HISTORY",
    "bar_left_full": "BAR_LEFT_FULL", "bar_mid_full": "BAR_MID_FULL", "bar_mid_empty": "BAR_MID_EMPTY",
    "bar_right_empty": "BAR_RIGHT_EMPTY", "bar_right_full": "BAR_RIGHT_FULL",
}

UI_SLOTS = {
    "ui_modules": "UI_MODULES", "ui_prefix": "UI_PREFIX", "ui_commands": "UI_COMMANDS",
    "ui_help": "UI_HELP", "ui_home": "UI_HOME", "ui_grid": "UI_GRID", "ui_information": "UI_INFORMATION",
    "ui_moderation": "UI_MODERATION", "ui_server": "UI_SERVER", "ui_utility": "UI_UTILITY",
    "ui_socials": "UI_SOCIALS", "ui_permissions": "UI_PERMISSIONS", "ui_parameters": "UI_PARAMETERS",
    "ui_warning": "UI_WARNING", "ui_aliases": "UI_ALIASES", "ui_manipulation": "UI_MANIPULATION",
    "ui_music": "UI_MUSIC", "ui_voice": "UI_VOICE", "ui_economy": "UI_ECONOMY",
    "ui_fun": "UI_FUN", "ui_security": "UI_SECURITY",
    "ui_previous": "UI_PREVIOUS", "ui_next": "UI_NEXT", "ui_expand": "UI_EXPAND",
    "ui_collapse": "UI_COLLAPSE", "ui_return": "UI_RETURN", "ui_close": "UI_CLOSE",
    "ui_vm_lock": "UI_VM_LOCK",
    "ui_vm_unlock": "UI_VM_UNLOCK",
    "ui_vm_hide": "UI_VM_HIDE",
    "ui_vm_unhide": "UI_VM_UNHIDE",
    "ui_vm_rename": "UI_VM_RENAME",
    "ui_vm_claim": "UI_VM_CLAIM",
    "ui_vm_increase": "UI_VM_INCREASE",
    "ui_vm_decrease": "UI_VM_DECREASE",
    "ui_vm_delete": "UI_VM_DELETE",
    "ui_vm_info": "UI_VM_INFO",
    "ui_setup_used": "UI_SETUP_USED",
    "ui_roleplay_back": "UI_ROLEPLAY_BACK", "ui_roleplay_denied": "UI_ROLEPLAY_DENIED",
    "ui_banner": "UI_BANNER", "ui_user": "UI_USER", "ui_avatar": "UI_AVATAR",
    "ui_page_jump": "UI_PAGE_JUMP", "ui_stats_card": "UI_STATS_CARD",
    "ui_stats_overview": "UI_STATS_OVERVIEW", "ui_stats_graph": "UI_STATS_GRAPH",
    "ui_stats_members": "UI_STATS_MEMBERS", "ui_info_users": "UI_INFO_USERS",
    "ui_info_servers": "UI_INFO_SERVERS", "ui_info_created": "UI_INFO_CREATED",
    "ui_info_latency": "UI_INFO_LATENCY", "ui_info_launched": "UI_INFO_LAUNCHED",
    "ui_info_clusters": "UI_INFO_CLUSTERS", "ui_info_restarted": "UI_INFO_RESTARTED",
    "ui_info_support": "UI_INFO_SUPPORT", "ui_info_website": "UI_INFO_WEBSITE",
    "ui_online": "UI_ONLINE", "ui_members": "UI_MEMBERS", "ui_bots": "UI_BOTS",
    "ui_separator": "UI_SEPARATOR",
}
_ATTRS.update(UI_SLOTS)


# ---- Developer panel icons (slots: dev_<key>) ----
DEV = {
    "info": "ℹ️", "control": "⚙️", "ext": "🧩", "code": "💻", "db": "🗄️", "guild": "🌐",
    "user": "👤", "blacklist": "⛔", "security": "🛡️", "emoji": "😀", "misc": "🧰",
}


def cat_slot(name: str) -> str:
    return "cat_" + "".join(c for c in name.lower() if c.isalnum())


def all_slots() -> list[str]:
    return list(_ATTRS) + [cat_slot(n) for n in CATEGORY] + [f"dev_{k}" for k in DEV]


def reload():
    """data/emojis.json padho aur upar ke constants/CATEGORY badal do."""
    try:
        with open(_PATH) as file:
            data = _json.load(file)
    except (OSError, ValueError):
        return 0
    g = globals()
    n = 0
    for slot, value in data.items():
        if slot.startswith("dev_") and slot[4:] in DEV:
            DEV[slot[4:]] = value
            n += 1
        elif slot in _ATTRS:
            g[_ATTRS[slot]] = value
            n += 1
        else:
            for name in CATEGORY:
                if cat_slot(name) == slot:
                    CATEGORY[name] = value
                    n += 1
    return n


reload()
