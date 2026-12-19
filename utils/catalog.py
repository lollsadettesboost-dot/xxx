# Help panel ka structure — original ke category pages se (screenshots + videos).
# Format: "Category": (dropdown description, page description, {group: [commands]})
CATEGORIES = {
    "Security": ("Protect your server from nukers, rogue bots and mass actions",
                 "Protect your server from nukers, malicious bots and mass pings", {
        "Antinuke": ["antinuke enable", "antinuke disable", "antinuke config", "antinuke status", "antinuke reset"],
        "Whitelist": ["whitelist add", "whitelist remove", "whitelist"],
        "Extraowner": ["extraowner add", "extraowner remove", "extraowner manage", "extraowner reset"]}),
    "Moderation": ("Kick, ban, mute, warn and manage your members", "Moderation tools for managing your server", {
        "Moderation": ["kick", "purge", "ban", "unban", "tempban", "softban", "warn", "warnings", "clearwarn", "mute",
                       "unmute", "lock", "unlock", "hide", "unhide", "slowmode", "nick", "ar", "rr", "roleicon",
                       "cleanup", "editsnipe", "snipe", "ghostping"],
        "Role": ["role add", "role remove"],
        "List": ["list boosters", "list bots", "list bans", "list roles", "list inrole"],
        "Autorole": ["autorole add", "autorole remove", "autorole show"],
        "Channel": ["channel create", "channel rename", "channel move", "channel topic"],
        "Delete": ["delete channel", "delete role", "delete emoji"]}),
    "Logging": ("Log server events to dedicated channels", "Log server events to dedicated channels", {
        "Logging": ["logging setup", "logging enable", "logging disable", "logging reset"]}),
    "Automod": ("Auto-moderate spam, links, bad words and more", "Automatically moderate spam, links, bad words and more", {
        "Automod": ["automod setup", "automod enable", "automod disable", "automod reset", "automod whitelist"]}),
    "Greet & Farewell": ("Welcome and farewell messages with custom styles",
                         "Welcome new members on join and send farewell messages on leave", {
        "Greet": ["greet setup", "greet test", "greet reset", "!Use **variables** command to see available variables."],
        "Farewell": ["farewell setup", "farewell test", "farewell reset", "!Use **variables** command to see available variables."]}),
    "Leveling": ("XP leveling with rank cards and leaderboards", "XP-based leveling with rank cards and leaderboards", {
        "Leveling": ["leveling setup", "leveling enable", "leveling disable", "leveling config",
                     "leveling reset", "leveling rank"],
        "Leaderboard": ["leaderboard lvl"]}),
    "Music": ("Play music from Spotify, YouTube, SoundCloud and more",
              "Full-featured music player — Spotify, YouTube, SoundCloud and more", {
        "Music": ["play", "search", "spotify", "similar", "nowplaying", "queue", "skip", "skipto", "previous", "pause",
                  "resume", "stop", "volume", "seek", "loop", "shuffle", "move", "remove", "clear", "grab", "join",
                  "rejoin", "leave", "forcefix", "247", "autoplay", "fairplay", "lyrics", "like", "dislike",
                  "showliked", "playliked", "clearliked", "npstyle"]}),
    "LastFm": ("Connect your Last.fm account and view your listening charts",
               "Connect a Last.fm account, check recent listening, and view top album charts", {
        "Last.fm": ["lastfm login", "lastfm logout", "lastfm now", "lastfm recent", "lastfm chart", "lastfm profile"]}),
    "Giveaways": ("Create, end and reroll server giveaways", "Create and manage Discord giveaways", {
        "Giveaway": ["giveaway start", "giveaway edit", "giveaway reroll", "giveaway end"]}),
    "Voicemaster": ("Join2Create private voice channels for members",
                    "Join2Create system — members join a creator channel to get their own private voice channel they can fully control", {
        "Voicemaster": ["voicemaster setup", "voicemaster reset", "voicemaster config"]}),
    "Suggestions": ("Let members submit and vote on suggestions", "Let members submit and vote on ideas", {
        "Suggestions": ["suggestions setup", "suggestions reset"]}),
    "Feedback": ("Collect member feedback in a dedicated channel", "Let members leave reviews via a dedicated channel", {
        "Feedback": ["feedback setup", "feedback reset"]}),
    "Staff": ("Staff application forms for your members", "Customizable staff application forms for members", {
        "Staff": ["staff setup", "staff enable", "staff disable", "staff reset", "staff apply"]}),
    "Tickets": ("Support ticket system with categories and panels",
                "Full-featured support ticket system with categories, panels and ticket management", {
        "Ticket": ["ticket setup", "ticket reset", "ticket panelsend", "ticket claim", "ticket close", "ticket rename",
                   "ticket transfer", "ticket adduser", "ticket removeuser", "ticket transcript"],
        "Category": ["category add", "category remove", "category list"],
        "Support Role": ["supportrole add", "supportrole remove", "supportrole list"]}),
    "Automation": ("Auto-respond and auto-react to message keywords", "Auto-respond or react to messages based on keywords", {
        "Autoresponder": ["autoresponder create", "autoresponder remove", "autoresponder list"],
        "Autoreact": ["autoreact create", "autoreact remove", "autoreact list"]}),
    "Utility": ("Server info, user info, tools and more", "Server, member, and bot information plus general tools", {
        "Server & Member Info": ["serverinfo", "userinfo", "roleinfo", "channelinfo", "vcinfo", "accountage", "lastseen",
                                 "membercount", "boostcount", "permissions", "audit"],
        "Profiles & Avatars": ["avatar", "banner", "guildbanner", "profile", "profileedit", "get pfp", "get banner"],
        "Bot Info & Support": ["help", "support", "report", "invite", "vote", "premium", "stats", "users", "about",
                               "uptime", "ping", "src"],
        "Server Settings": ["customize", "prefix", "prefix set", "prefix remove", "prefix self", "rolecreate", "roledelete"],
        "General Tools": ["embed", "container", "math"],
        "IP & Domain Lookups": ["ip lookup", "ip whois", "ip abuse", "ip asn", "ip ptr", "ip subnet", "ip ping",
                                "domain lookup", "domain dns", "domain ssl", "domain ip", "domain availability", "domain sub"]}),
    "Autopost": ("Post images to channels on a set interval", "Automatically post images to channels every 45 seconds", {
        "Autopost": ["autopost setup", "autopost config", "autopost reset"]}),
    "Selfrole": ("Self-assignable role panels for members", "Self-role panel so members can pick their own roles", {
        "Selfrole": ["selfrole setup", "selfrole config", "selfrole reset"]}),
    "Tracking": ("Track invites, messages and voice time", "Track invites, messages and voice time across your server", {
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
                     "surprised", "sweat", "thumbsup", "tickle", "tired", "wave", "wink", "woah", "yawn", "yay"]}),
    "LiveLeaderboard": ("Live updating chat leaderboards", "Live updating chat leaderboards for daily, weekly, and monthly", {
        "Liveleaderboard": ["liveleaderboard setup", "liveleaderboard reset"]}),
    "Misc": ("Profile cards, polls, timers, AI tools and more", "AI, search, media, and personal productivity commands", {
        "AI Tools": ["ai ask", "ai qwen", "ai reason", "ai tts", "ai ocr", "recap"],
        "Personal & Productivity": ["afk", "todo", "timezone", "timer start", "timer pause", "timer resume", "timer end",
                                    "reminder add", "reminder list", "reminder remove"],
        "Polls": ["poll create", "poll end"],
        "Search & Discovery": ["github", "imdb", "screenshot", "youtube", "pinterest", "define", "sherlock",
                               "get wallpaper", "lens", "search web", "search images", "search news"],
        "Media": ["fix"],
        "Misc": ["8ball"]}),
    "Image & Meme Tools": ("Create memes, apply image effects and work with emoji images",
                           "Create memes, apply image effects, remove backgrounds, and work with emoji images", {
        "Image & Meme Tools": ["enlarge", "steal", "rbg", "drake", "poo", "didyoumean", "wanted", "sadcat", "alert",
                               "facts", "quote", "randomquote", "caption", "rip", "distracted", "twobuttons",
                               "changemymind", "blur", "canny", "glitch", "invert", "reflection"]}),
}

# Kuch categories ka page title dropdown se alag hai (original jaisa)
PAGE_TITLE = {"Giveaways": "Giveaway"}
