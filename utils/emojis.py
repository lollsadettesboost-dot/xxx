# Apne custom emojis yahan daalo, format: "<:name:id>" ya "<a:name:id>"
# Abhi normal unicode placeholders hain, bot bina emojis ke bhi chalega.
TICK = "✅"
CROSS = "❌"
WARN = "⚠️"
ARROW = "›"
HELP = "🦉"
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


def replace_legacy_prefix(name: str) -> str:
    return "liability" + name[len("hedwig"):] if name.lower().startswith("hedwig") else name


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
import os as _os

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
        data = _json.load(open(_PATH))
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
