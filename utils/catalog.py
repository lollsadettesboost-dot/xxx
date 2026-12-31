from utils.texttools import TEXT_COMMANDS
from utils.mathtools import MATH_COMMANDS
from utils.funtools import FUN_TEXT_COMMANDS, GENERATOR_COMMANDS, USER_FUN_COMMANDS
from utils.imagefx import EFFECTS
from utils.roleplay_actions import GIF_ACTIONS, TEXT_ACTIONS

# Help panel ka structure — original ke category pages se (screenshots + videos).
# Format: "Category": (dropdown description, page description, {group: [commands]})
CATEGORIES = {
    "Security": ("Protect your server from nukers, rogue bots and mass actions",
                 "Protect your server from nukers, malicious bots and mass pings", {
        "Antinuke": ["antinuke enable", "antinuke disable", "antinuke config", "antinuke punishment", "antinuke threshold", "antinuke module", "antinuke modules", "antinuke recovery", "antinuke status", "antinuke reset", "security", "modconfig", "setlimit", "setpunishment", "antilimit", "!AntiNuke acts immediately by default; configured thresholds and modules change protection."],
        "AntiRaid": ["antiraid on", "antiraid off", "antiraid status", "antiraid action", "antiraid threshold", "antiraid window", "antiraid unlock"],
        "Age Screening": ["addc", "delc", "amlist", "amlog", "modr", "reqattach", "unreqattach", "!Screened channels remove messages without a stated adult age."],
        "Incident Controls": ["honeypot setup", "honeypot remove", "panic", "incidents", "!Honeypot channels ban non-administrators who post in them."],
        "Risk Monitoring": ["riskyroles add", "riskyroles remove", "riskyroles action", "riskyroles list", "riskypermission", "riskexempt add", "riskexempt remove", "!Risk monitor exemptions are separate from the AntiNuke whitelist."],
        "Permission Labels": ["fakepermissions add", "fakepermissions remove", "fakepermissions list", "!Labels do not grant permissions or bypass checks."],
        "Whitelist": ["whitelist add", "whitelist remove", "whitelist", "whitelistcheck", "protect", "bind staff", "staffrole", "!Staff role labels do not grant AntiNuke exemptions."],
        "Extraowner": ["extraowner add", "extraowner remove", "extraowner manage", "extraowner reset"]}),
    "Moderation": ("Kick, ban, mute, warn and manage your members", "Moderation tools for managing your server", {
        "Moderation": ["kick", "purge", "ban", "unban", "tempban", "softban", "warn", "warnings", "clearwarn", "mute",
                       "unmute", "lock", "unlock", "hide", "unhide", "slowmode", "nick", "ar", "rr", "roleicon",
                       "cleanup", "editsnipe", "snipe", "reactionsnipe", "ghostping"],
        "Command Controls": ["moderation", "moderation on", "moderation off", "moderation add", "moderation remove", "moderation list"],
        "Moderation Notes": ["note", "notes", "clearnotes", "case", "cases", "history", "mutehistory", "editcase", "deletecase", "clearsnipe", "removeafk", "prunedry", "warnthreshold", "warnthresholds", "appeal", "modlog", "modlogs", "modreport"],
        "Role": ["role add", "role remove", "rolecolor", "rolehoist", "rolemention", "rolepos", "roleperms", "massrole", "roleaddall", "roleremoveall", "temprole", "resetnick", "decancer", "modnick", "fn", "inactive remove", "addr inactive", "boosterrole create", "boosterrole color", "boosterrole rename", "boosterrole icon", "boosterrole delete"],
        "List": ["list boosters", "list bots", "list bans", "list roles", "list inrole"],
        "Autorole": ["autorole add", "autorole remove", "autorole show", "autorole off"],
        "Channel": ["channel create", "channel rename", "channel move", "channel topic", "channelcreate", "channeldelete", "channelclone", "tempchannel", "categorycreate", "topic", "rename", "nuke", "lockall", "unlockall", "hideall", "unhideall", "slowmodeall", "slowmodechannel", "separate", "sortcategory"],
        "Delete": ["delete channel", "delete role", "delete emoji"]}),
    "Logging": ("Log server events to dedicated channels", "Log server events to dedicated channels", {
        "Logging": ["logging setup", "logging enable", "logging disable", "logging reset"]}),
    "Automod": ("Auto-moderate spam, links, bad words and more", "Automatically moderate spam, links, bad words and more", {
        "Automod": ["automod setup", "automod config", "automod enable", "automod disable", "automod reset", "automod whitelist", "imageonly", "antiselfreact"],
        "Filters": ["filter", "censor", "antilinks", "antiinvites", "antispam", "anticaps", "filterexempt"]}),
    "Greet & Farewell": ("Welcome and farewell messages with custom styles",
                         "Welcome new members on join and send farewell messages on leave", {
        "Greet": ["greet setup", "greet test", "greet reset", "pingonjoin", "pingonjoin add", "pingonjoin remove", "pingonjoin on", "pingonjoin off", "!Use **variables** command to see available variables."],
        "Farewell": ["farewell setup", "farewell test", "farewell reset", "!Use **variables** command to see available variables."]}),
    "Leveling": ("XP leveling with rank cards and leaderboards", "XP-based leveling with rank cards and leaderboards", {
        "Leveling": ["leveling setup", "leveling enable", "leveling disable", "leveling config",
                     "leveling reset", "leveling rank", "setlevel", "resetxp", "xplb"],
        "Leaderboard": ["leaderboard lvl"]}),
    "Music": ("Play music from Spotify, YouTube, SoundCloud and more",
              "Full-featured music player — Spotify, YouTube, SoundCloud and more", {
        "Music": ["play", "playnow", "search", "spotify", "similar", "nowplaying", "queue", "skip", "skipto", "previous", "pause",
                  "resume", "stop", "volume", "seek", "forward", "rewind", "replay", "preset", "loop", "shuffle", "move", "remove", "clear", "grab", "join",
                  "rejoin", "leave", "forcefix", "247", "autoplay", "fairplay", "lyrics", "like", "dislike",
                  "showliked", "playliked", "clearliked", "npstyle"]}),
    "LastFm": ("Connect your Last.fm account and view your listening charts",
               "Connect a Last.fm account, check recent listening, and view top album charts", {
        "Last.fm": ["lastfm login", "lastfm logout", "lastfm now", "lastfm recent", "lastfm chart", "lastfm profile", "topartists", "toptracks", "topalbums", "fmprofile"]}),
    "Giveaways": ("Create, end and reroll server giveaways", "Create and manage Discord giveaways", {
        "Giveaway": ["giveaway start", "giveaway list", "giveaway edit", "giveaway reroll", "giveaway end"]}),
    "Voicemaster": ("Join2Create private voice channels for members",
                    "Join2Create system — members join a creator channel to get their own private voice channel they can fully control", {
        "Voicemaster": ["voicemaster setup", "voicemaster reset", "voicemaster config", "voicemaster claim", "voicemaster lock", "voicemaster unlock", "voicemaster hide", "voicemaster unhide", "voicemaster limit", "voicemaster rename", "voicemaster permit", "voicemaster reject", "voicemaster transfer", "voicemaster kick", "jointocreate"],
        "Voice Controls": ["vclimit", "vcname", "setbitrate", "vclock", "vcunlock", "vcdeafen", "vcundeafen", "vcmove"]}),
    "Suggestions": ("Let members submit and vote on suggestions", "Let members submit and vote on ideas", {
        "Suggestions": ["suggestions setup", "suggestions reset"]}),
    "Feedback": ("Collect member feedback in a dedicated channel", "Let members leave reviews via a dedicated channel", {
        "Feedback": ["feedback setup", "feedback reset"]}),
    "Staff": ("Staff application forms for your members", "Customizable staff application forms for members", {
        "Staff": ["staff setup", "staff enable", "staff disable", "staff reset", "staff apply"]}),
    "Tickets": ("Support ticket system with categories and panels",
                "Full-featured support ticket system with categories, panels and ticket management", {
        "Ticket": ["ticket setup", "ticket form", "ticket reset", "ticket panelsend", "ticket create", "ticket close", "ticket rename",
                   "ticket adduser", "ticket removeuser", "ticket transcript", "ticket controls", "ticket log"],
        "Additional Panels": ["ticketpanel setup", "ticketpanel list", "ticketpanel manage", "ticketpanel send", "ticketpanel delete", "ticketpanel timeout"],
        "Category": ["category add", "category remove", "category list"],
        "Support Role": ["supportrole add", "supportrole remove", "supportrole list"]}),
    "Automation": ("Auto-respond and auto-react to message keywords", "Auto-respond or react to messages based on keywords", {
        "Autoresponder": ["autoresponder create", "autoresponder remove", "autoresponder list",
                          "autorespond add", "autorespond remove", "autorespond list"],
        "Sticky Messages": ["sticky", "sticky off"],
        "Highlights": ["highlight add", "highlight remove", "highlight list", "highlight clear"],
        "Text Echoes": ["brainrotlock", "uwulock"],
        "Bump Reminders": ["bumpchannel", "bumpreminder"],
        "Social Embeds": ["keto", "keto on", "keto off", "keto delete", "keto channel", "keto all"],
        "Twitter Feed": ["twitterfeed", "twitterfeed add", "twitterfeed remove", "twitterfeed channel", "twitterfeed interval", "twitterfeed filter", "twitterfeed rsshub", "twitterfeed on", "twitterfeed off", "twitterfeed check", "twitterfeed run", "twitterfeed reset"],
        "Video Scraper": ["config", "config add", "config remove", "config target", "config schedule", "config rename", "config embed", "config on", "config off", "config run", "config reset", "!Source histories cycle after reaching the end."],
        "Custom Commands": ["cc add", "cc remove", "cc list", "alias add", "alias remove", "alias list", "disable", "enable", "disabled"],
        "Tags": ["tag", "tag add", "tag edit", "tag remove", "tag info", "tag list"],
        "Reaction Roles": ["reactionrole"],
        "Starboard": ["starboard", "starboard off"],
        "Autoreact": ["autoreact create", "autoreact remove", "autoreact list", "reactiontrigger add", "reactiontrigger remove", "reactiontrigger list"]}),
    "Utility": ("Server info, user info, tools and more", "Server, member, and bot information plus general tools", {
        "Server & Member Info": ["serverinfo", "userinfo", "roleinfo", "channelinfo", "vcinfo", "accountage", "lastseen",
                                 "membercount", "boostcount", "permissions", "audit", "identify", "shared", "mutual", "shards", "inviteinfo2", "picperms"],
        "Extra Lookup": ["weather", "urban", "minecraft", "roblox", "rolimons", "qr"],
        "Invites & Threads": ["createinvite", "listinvites", "deleteinvite", "deleteallinvites", "firstmessage", "thread create", "thread close", "thread open", "thread lock", "thread unlock", "thread rename", "thread add", "thread remove", "archive", "unarchive"],
        "More Information": ["emojiinfo", "stickerinfo", "stickers", "joined", "created", "serverage", "snowflake", "timestamp", "charinfo", "color", "hex", "id", "joincount", "rolecount", "onlinecount", "admins", "mods", "bots", "find", "memberpos", "channellist", "voicelist", "serverfeatures", "channelpermissions", "userperms", "botperms", "servericon", "boostinfo", "roleall", "inrole", "newmembers", "oldmembers", "stafflist", "bans", "guild", "guildstats"],
        "Server Extras": ["emojilist", "stickerlist", "emojicount", "stickercount", "rolelist", "textchannels", "voicechannels",
                          "categorylist", "channelcount", "biggestrole", "smallestrole", "norole", "rolecolorlist", "mentionableroles",
                          "hoistedroles", "everyoneperms", "vlevel", "cflevel", "tierperks", "splash", "discoverysplash",
                          "oldestchannel", "newestchannel", "threadlist", "threadcount", "inactivethreads", "webhooklist", "videocount", "sysinfo", "afklist"],
        "Profiles & Avatars": ["avatar", "banner", "guildbanner", "profile", "profileedit", "get pfp", "get banner"],
        "Bot Info & Support": ["help", "support", "report", "invite", "vote", "premium", "premium status", "boost", "unboost", "premiumboosts", "stats", "users", "about",
                               "uptime", "ping", "src"],
        "Messaging": ["say", "say2", "announce", "dm", "massdm", "massdmstop", "createembed", "copyembed", "react", "unreact", "editbot", "deletebot", "pinmessage", "unpin", "pins", "movepin", "copycat", "webhook create", "webhook delete", "webhook list"],
        "Server Settings": ["customize", "prefix", "prefix set", "prefix remove", "prefix self", "rolecreate", "roledelete", "setname", "setdescription", "verification", "contentfilter", "vanity", "boostgoal", "schedule", "serverrules", "sets", "nsfwcheck", "nsfw", "sfw", "channelpos"],
        "Server Backups": ["server create", "server list", "server info", "server load", "server restore", "server delete", "!Restores stop and restart the bot for offline maintenance."],
        "General Tools": ["embed", "container", "math"],
        "IP & Domain Lookups": ["ip lookup", "ip whois", "ip abuse", "ip asn", "ip ptr", "ip subnet", "ip ping",
                                "domain lookup", "domain dns", "domain ssl", "domain ip", "domain availability", "domain sub"]}),
    "Autopost": ("Post images to channels on a set interval", "Automatically post images to channels every 45 seconds", {
        "Autopost": ["autopost setup", "autopost config", "autopost reset"]}),
    "Selfrole": ("Self-assignable role panels for members", "Self-role panel so members can pick their own roles", {
        "Selfrole": ["selfrole setup", "selfrole config", "selfrole reset"]}),
    "Tracking": ("Track invites, messages and voice time", "Track invites, messages and voice time across your server", {
        "Member History": ["namehistory", "avatarhistory", "clearnames", "churn", "funnel", "newusers", "recover", "invitetop"],
        "Channel Counters": ["counter create", "counter delete", "counter list"],
        "Tracking": ["invites", "inviter", "invited", "inviteinfo", "addinvites", "removeinvites", "clearinvites",
                     "resetmyinvites", "invitesleaderboard", "messages", "addmessages", "removemessages",
                     "clearmessages", "resetmymessages", "vc", "addvctime", "reducevctime", "clearvoice", "resetmyvoice"],
        "Leaderboard": ["leaderboard invites", "leaderboard votes", "leaderboard messages", "leaderboard dailymessages",
                        "leaderboard voice", "leaderboard dailyvoice", "leaderboard weeklyvoice"],
        "Reset Time": ["setresettime weeklyvoice", "setresettime dailyvoice"]}),
    "Roleplay": ("Anime roleplay actions with GIFs", "Anime-style roleplay actions with GIFs", {
        "Roleplay": ["airkiss", "angrystare", "bite", "bleh", "brofist", "celebrate", "cheers", "clap", "confused",
                     "cool", "cry", "cuddle", "dance", "drool", "evillaugh", "facepalm", "handhold", "happy",
                     "headbang", "hug", "kiss", "laugh", "lick", "love", "mad", "nervous", "nom", "nuzzle", "nyah",
                     "pat", "peek", "pinch", "poke", "pout", "punch", "sad", "scared", "shout", "shrug", "shy",
                     "sigh", "sip", "slap", "sleep", "slowclap", "smack", "smile", "sneeze", "sorry", "stare",
                     "surprised", "sweat", "thumbsup", "tickle", "tired", "wave", "wink", "woah", "yawn", "yay", *GIF_ACTIONS, *TEXT_ACTIONS, "sex", "fuck", "roleplay", "interact", "spark"]}),
    "LiveLeaderboard": ("Live updating chat leaderboards", "Live updating chat leaderboards for daily, weekly, and monthly", {
        "Liveleaderboard": ["liveleaderboard setup", "liveleaderboard reset"]}),
    "Misc": ("Profile cards, polls, timers, AI tools and more", "AI, search, media, and personal productivity commands", {
        "AI Tools": ["ai ask", "ai qwen", "ai reason", "ai tts", "ai ocr", "ocr", "recap"],
        "Personal & Productivity": ["afk", "todo", "todo complete", "todo list", "timezone", "settz", "tzlist", "password", "token", "timer start", "timer pause", "timer resume", "timer end",
                                    "reminder add", "reminder list", "reminders", "reminder remove"],
        "Personal Notes": ["bio", "bio set", "diary", "diary write", "diary read", "confessions", "confess"],
        "Polls": ["poll create", "poll end"],
        "External Lookups": ["joke", "fact", "catfact", "dogfact", "cat", "dog", "fox", "duck", "panda", "meme", "translate", "crypto", "pypi", "news", "google", "soundcloud", "instagram", "tiktok", "twitter", "twitch", "bible", "quran", "league", "valorant"],
        "Search & Discovery": ["github", "imdb", "screenshot", "youtube", "pinterest", "define", "sherlock",
                               "get wallpaper", "lens", "search web", "search images", "search news"],
        "Media": ["fix"],
        "Text Tools": [*TEXT_COMMANDS, "bold", "italic", "strikethrough", "underline", "spoiler", "codeblock", "repeattext"],
        "Math & Conversions": list(MATH_COMMANDS),
        "Generators": [*GENERATOR_COMMANDS, "lipsum"],
        "Birthdays": ["birthday", "birthday set", "birthday remove", "birthday channel", "birthday list", "birthday today"],
        "Economy": ["balance", "daily", "objectives", "weekly", "monthly", "work", "crime", "rob", "transfer", "deposit", "withdraw",
                    "transactions", "richlist", "economy", "tier", "credit", "loan", "bankrupt", "business", "business buy",
                    "business collect", "market", "tax", "bet", "gamble", "blackjack", "plinko", "roulette", "highlow", "scratch", "bombs",
                    "ladder", "crash", "addbalance", "removebalance", "setbal", "resetbalance", "resetbal"],
        "Misc": ["8ball"]}),
    "Fun & Games": ("Games and social prompts", "Play games, share prompts and have fun", {
        "Fun Extras": [*FUN_TEXT_COMMANDS, *USER_FUN_COMMANDS, "roll", "dice", "rps", "quickpoll", "number", "flag", "flags", "ship", "hack"],
        "Games": ["tictactoe", "numberguess", "wyr", "neverhaveiever", "truthordare", "slots", "team", "boomer", "randomhex", "randomuser"]}),
    "Image & Meme Tools": ("Create memes, apply image effects and work with emoji images",
                           "Create memes, apply image effects, remove backgrounds, and work with emoji images", {
        "Image & Meme Tools": ["enlarge", "steal", "steals", "raw", "emoji add", "emoji remove", "emoji rename", "emoji rename all", "emoji list", "findemoji", "find-sticker", "steal-sticker", "emoji2sticker", "sticker2emoji", "rename-emoji", "rename-sticker", "sticker rename", "sticker rename all", "sticker", "rbg", "drake", "poo", "didyoumean", "wanted", "sadcat", "alert",
                               "facts", "quote", "randomquote", "caption", "rip", "distracted", "twobuttons",
                               "changemymind", "blur", "canny", "glitch", "invert", "reflection", *EFFECTS]}),
}

# Kuch categories ka page title dropdown se alag hai (original jaisa)
PAGE_TITLE = {"Giveaways": "Giveaway"}
