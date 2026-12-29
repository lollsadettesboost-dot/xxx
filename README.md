# Liability — Phase 1

## Deploy su Railway (basta la variabile TOKEN)
1. Carica il contenuto di questa cartella su un repo GitHub (`main.py` deve stare nella radice del repo).
2. Railway -> **New Project** -> **Deploy from GitHub repo** -> scegli il repo.
3. Nel servizio apri **Variables** e aggiungi **`TOKEN`** = il token del bot. Fine: il resto e' opzionale.
4. Developer Portal -> **Bot** -> attiva **Server Members Intent** e **Message Content Intent** (senza, il bot si ferma con un errore chiaro nei log).
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:440990aa92f14b7db09a11b0d0d28e8d64bd7a5bc8925710b0c94d053d457582 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:c465aa0324b71ba4ed8d83bda2949b29c6dc6d6f40e8cefa7a472bda71cd09fb -->

5. **Consigliato:** nel servizio -> **Settings -> Volumes -> Add Volume**, mount path `/data`. Il bot lo rileva e salva lì SQLite ed emoji; senza volume questi dati possono andare persi a ogni deploy.

<!-- /coderabbit-ai-generated:v1 -->

Per `config`, imposta `DATABASE_URL` su PostgreSQL con permessi di creazione tabelle: configurazione, sorgenti verificate e cursori vengono salvati in tabelle Liability separate e sopravvivono ai deploy. Le sorgenti importate vanno verificate da un amministratore con accesso ai canali; anche il bot deve poterli leggere. Senza PostgreSQL, `config` usa SQLite e richiede il volume persistente. Se PostgreSQL non è raggiungibile, `config` non ripiega su una copia locale obsoleta. La pubblicazione su Discord e il salvataggio del cursore sono operazioni separate: un'interruzione tra le due può causare un duplicato.

<!-- /coderabbit-ai-generated:v1 -->

Il link d'invito ("Invite Me") viene generato da solo a partire dal token. Variabili opzionali: vedi `.env.example`.

Da sapere:
- **Musica:** serve un server Lavalink v4 raggiungibile (`LAVALINK_URI`, `LAVALINK_PASSWORD`). Senza, il bot parte lo stesso e tutto il resto funziona, ma i comandi musicali no.
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:616788a69d0098574cf8724b849e3f9c7ef92c8455d703bb873b165092f674dc -->

- **Server piccoli:** il bot può restare nel server indipendentemente dal numero di membri.

<!-- /coderabbit-ai-generated:v1 -->
- **Owner:** senza `OWNER_IDS` il proprietario e' chi possiede l'applicazione sul Developer Portal.
- **Comandi `dev py/sh/sql`:** eseguono codice sul server. Per disattivarli imposta `ENABLE_DEV_EXEC=false`.

## Setup
1. `pip install -r requirements.txt`
2. `.env.example` ko `.env` naam se copy karo aur token + links bharo
3. Developer Portal mein **Message Content** aur **Server Members** intents ON karo
4. `python main.py`

## Level card: Wizley style
- Level-up and rank cards now use `utils/levelup_card.py` (banner / blurred-avatar background, avatar + decoration, LEVEL panel, Poppins fonts in `assets/fonts/`). `leveling style` command removed.

## Phase 21: Player bar 10 pieces (har piece = song length/10, tabhi edit), emoji sync fast (ek fetch, 4 parallel, skip uploaded, `emojis sync force`)

## Phase 20: Command help embed poore bot mein
- Jis command ko argument chahiye, argument missing / galat hone par "Command: ..." embed aata hai (Aliases, Parameters, Information, Usage) - `errors.py` ka handler ab saare UserInputError cover karta hai
- Jo commands khud argument check karte the (giveaway start, poll create, steal, quote, ai ocr, lens, timer/reminder time, slowmode, roleicon, skipto/move/remove, npstyle, lyrics, setresettime, vcinfo, math, ip lookup/whois/subnet, autoreact create, sherlock, todo remove, owner emojis/premium) unpe bhi wahi embed (`show_usage(ctx)`)
- Jin commands ko argument nahi chahiye unpe koi badlav nahi

## Phase 13: Emojis (tumhari Phase12 zip ke upar)
- Har icon ka ek **slot**: 23 category icons (`cat_security`, `cat_music`, ...), tick/cross/warn/loading, music buttons (prev, pause, play, next, restart, more, stop, queue, lyrics, add, search, similar, like, liked, volume, loop, shuffle, history), star, bar pieces.
- `emoji_images/` mein **original (apne banaye) icons** + progress bar pieces hain. `tools/make_icons.py` se dobara/alag style mein bana sakte ho.
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:e0a286640a9d4402b1210d1a3f791e998bc808f5435625f7fb956bc21b427dc5 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:57e04c28c5864c34172c4742fd52ff919c0760cd5d76c5b64b2ae222c6f73eed -->

- Con `AUTO_SYNC_EMOJIS=true`, all’avvio gli slot elencati in `emoji_images/white-slots.json` vengono associati alle versioni bianche caricate come nuove emoji dell’applicazione. Le emoji originali non vengono eliminate e i messaggi già inviati mantengono i loro ID. Se il caricamento fallisce, lo slot mantiene il riferimento esistente e l’errore appare nei log. Gli altri slot già configurati vengono mantenuti; i riferimenti sono salvati in `data/emojis.json`.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->
- Owner commands: `,emojis sync` (folder dobara upload), `,emojis add <slot>` + image attach (ek slot badlo), `,emojis slots`, `,emojis list`, `,emojis reload`.
- **Emoji progress bar** (music player): `[neela left cap][10 pieces][right cap]`. Start par left cap neela aur baaki safed, song chalte chalte safed pieces neele hote jaate hain, poora hone par right cap bhi neela. Emoji na ho to purani image bar chalti hai.
- Player buttons icon-only: playing = prev, pause, next, restart, more; paused = prev, play, next, X.
- Feedback stars, search title, help dropdown aur page titles custom emojis use karte hain.

## Phase 11: stats + about + welcome/leave DM (videos ke hisaab se)
- `stats` ab server dashboard hai (image card): 4 tab (Messages / Overview / Activity / Membership) + period select (1D, 7D, 1M, 3M). Data `cogs/serverstats.py` khud track karta hai (messages, joins/leaves, voice) - bot add hone ke baad se count shuru hota hai. Card `utils/statscard.py` banata hai.
- `about`: LIABILITY banner, Latency/Uptime/Users/Servers, select se About / Instances / Credits pages, Invite Me + Support buttons. Credits mein Developer = `DEVELOPER_ID` (.env, default tumhari ID).
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:8a871501ff6c7f214eabc358adae4ab9cf2e41aff38f2e769a7d3827b9383182 -->

- Il messaggio di benvenuto usa il banner Liability (`assets/banners/liability.png`).

<!-- /coderabbit-ai-generated:v1 -->

## Phase 10: Banner titles + naye setup panels
- `assets/banners/` mein 7 banner images: selfrole, ticket, staff, automod, leveling, greet, farewell (spaced text ki jagah). Naya banner = `assets/banners/<name>.png` rakho aur panel mein `banner("<name>")` lagao.
- `utils/banners.py`: banner image message ke saath apne aap attach hoti hai (main.py mein `banners.install()`).
- Panels naye screenshots jaise: banner, quote description, divider, select, grey buttons. Automod: Configure + Confirm. Selfrole: Send Panel tab tak disabled jab tak roles + channel na chunein. Leveling setup: channel select + Confirm/Cancel. Greet/Farewell: server header hata ke banner + quote.

## Phase 9: Videos ke hisaab se update (tumhari musicplayer-fixed-v3 zip ke upar)
- Setup/reset/cancel messages: original jaisa quote-embed ("Leveling setup completed successfully.", server naam ke saath reset message)
- Ticket setup: "Ticket Setup — Configure" (Panel channel, Ticket channel category, Support role, Log channel), Section with Thumbnail / Media Gallery / Link Buttons Row, Add Questions modal, "Open a Ticket" modal
- Logging self-config page (5 channel menus + Confirm Setup), Logging Enabled card
- Automod: Configure modal (timeout/kick/ban + minutes), Already Enabled / Enabled cards
- Greet/Farewell: Normal Message + Variables, Embed Editor (Title, Description, Author, Footer, Color, Thumbnail, Image, Message Content, Link Buttons), container builder + accent color, {user} variable
- Autopost/Selfrole/Staff: spaced heading + quote, Staff "|" questions modal, Staff Applications Saved card, `staff apply` private channel Q&A
- Feedback: "Submit a Review" button, modal (rating, review, screenshot), review embed with stars
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:c7a669dfc5c9e8649a19979a54af0109577da90926b9cffaec71b7451282ae33 -->

- Voicemaster: red "Not Configured" card; bot features do not require a Premium subscription.

<!-- /coderabbit-ai-generated:v1 -->
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:59bf261572faa96a46144a7ee37abe21eb234583d5064ef638260b00c8daf5a8 -->

- music.py, events.py e emojis.py.

<!-- /coderabbit-ai-generated:v1 -->

## Phase 8: Music (Lavalink), Misc, LastFm — sab 357 commands complete
- Music: ek main Lavalink v4 node (.env: LAVALINK_URI, LAVALINK_PASSWORD), wavelink 3. Spotify ke liye Lavalink pe LavaSrc plugin, YouTube ke liye youtube-source plugin.
  play, search, spotify, similar, nowplaying, queue, skip, skipto, previous, pause, resume, stop, volume, seek, loop, shuffle, move, remove, clear,
  grab, join, rejoin, leave, forcefix, 247, autoplay, fairplay, lyrics (lrclib), like, dislike, showliked, playliked, clearliked, npstyle
- Misc: ai ask/qwen/reason/tts/ocr (GROQ_API_KEY), recap, afk, todo, timezone, timer start/pause/resume/end, reminder add/list/remove,
  poll create/end (native polls), github, imdb (OMDB_KEY), screenshot, youtube, pinterest, define, sherlock, get wallpaper, lens,
  search web/images/news, fix, 8ball
- LastFm: lastfm login/logout/now/recent/chart/profile (LASTFM_API_KEY)
- Note: `purge` ka `clear` alias aur `farewell` ka `leave` alias hata diya (music ke commands se clash)
- Welcome title centering: tumhari Phase7_Welcome-Centered wali file se

## Phase 7: Roleplay + Image & Meme Tools
- 60 roleplay actions (hug, kiss, pat, slap, ...) — GIFs otakugifs.xyz se (koi key nahi)
- enlarge, steal, rbg (REMOVEBG_KEY), drake, changemymind, distracted, twobuttons (memegen.link), wanted, rip, alert, didyoumean, facts, sadcat, poo, caption, quote, randomquote
- blur, canny, glitch, invert, reflection (image / @user / URL / reply)
- sadcat/poo ke liye apni base image: data/memes/sadcat.png, data/memes/poo.png

## Phase 6: Leveling, Tracking, Giveaways, Voicemaster, Selfrole, Autopost, LiveLeaderboard
- leveling setup/enable/disable/config (level roles, message)/style (5 card designs)/reset/rank + leaderboard lvl
- invites (fake detection), inviter, invited, inviteinfo, add/remove/clear/resetmy invites, messages, vc (voice time), leaderboard (invites/votes/messages/dailymessages/voice/dailyvoice/weeklyvoice), setresettime
- top.gg vote webhook (optional) + "Perks Expired" DM
- giveaway start/edit/end/reroll (🎉 react to join), voicemaster (Join to Create + control buttons), selfrole setup/config/reset, autopost (Male/Female/Anime/Banners), liveleaderboard
- Autopost images: data/autopost/<category>.txt mein image URLs daalo (Anime bina list ke bhi chalta hai)

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:3165458b7ec23582c41bf40d21b5bde78f18fad75f1a77f304da8866b18ec157 -->

## Command updates

- `autoreact` opens a setup panel; `autoreact add <keyword> <emoji>` also saves a reaction. Managing reactions requires Manage Server.
- `google image <query>` searches with DuckDuckGo and lets the requester browse up to five results. `google translate <language> <text>` and `translate` use MyMemory with English as the source language.
- `afk` toggles your AFK status; `afk <reason>` sets or updates it. The Clear AFK button only clears its own active session.
- `247` shows the saved voice channel. Use `247 on`, `247 <channel>` or `247 off` to change it; Lavalink is not required.
- `ticket` lists available subcommands. Advanced tickets support staff-only reopen and confirmed archive/delete; `ticket panel` manages additional panels with Administrator permission.

## Phase 5: Tickets, Staff, Suggestions, Feedback, Automation

<!-- /coderabbit-ai-generated:v1 -->
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:6a2d76b51c3e1e367ad86f49ed4c54cee44887c7ece0dcc5a66e79cc5e030b8b -->

- Ticket: configura il canale dei transcript con `ticket log` o nel pannello. <!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:fdf54b0e2ffc1f6fa0fe83fba5dbae084444d0812aa874f411376eac388bf793 -->

Il bot pubblica il file HTML nel canale configurato dopo la chiusura. Lo staff può riprovare con `ticket transcript`. Se il transcript non è stato archiviato, il canale del ticket viene conservato. Se la cancellazione programmata fallisce cinque volte, viene sospesa: dopo aver corretto il problema, lo staff può usare `ticket retrydelete` nel ticket. I pannelli avanzati con categorie pubblicati prima di questo aggiornamento vanno inviati di nuovo; anche i pulsanti importati del vecchio formato con categorie richiedono un nuovo invio.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:044bcfaabcff54f11f82b4cb85e29668476593296977b1d5ea6d93632107fcac -->

- category add (questions up to 5) / remove / list; `ticket form <category name or id>` edits existing questions. `category list` shows the IDs. Support roles: add / remove / list.

<!-- /coderabbit-ai-generated:v1 -->
- staff setup / enable / disable / reset / apply (Accept/Reject buttons + DM)
- suggestions setup / reset (vote buttons + thread), feedback setup / reset
- autoresponder create (auto-delete option) / remove / list, autoreact create / remove / list
- Grey text original jaisa (-# subtext), "Invalid Usage" message

## Phase 4: Utility (poori category) + help fix
- Help: category ke andar dusra module select karne par wahi message update hota hai (naya message nahi)
- serverinfo, userinfo, roleinfo, channelinfo, vcinfo, accountage, lastseen, membercount, boostcount, permissions, audit
- avatar, banner, guildbanner, profile, profileedit, get pfp, get banner
- support, report, invite, vote, premium, stats, users, about, uptime, ping, src
- customize nick, prefix remove, prefix self (personal prefix)
- embed builder, container builder, math
- ip lookup/whois/abuse/asn/ptr/subnet/ping, domain lookup/dns/ssl/ip/availability/sub

## Phase 3: Logging, Automod, Greet & Farewell
- logging setup (Auto Configure ya Select Channels) / enable / disable / reset — message, member, moderation, server, voice logs
- automod setup (10 modules, punishment, word list) / enable / disable / reset / whitelist
- greet & farewell setup (Normal Message / Embed / Container builder), test, reset, variables
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:0be7a92f9e12f04bc33b6307bd75b01e98fc87fe884d347375ade2e945fd54f5 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:baf5031dea24ef3f42f52bae0f35b452828e7656d6fe66ff3fc64eb291ffc900 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:4b303c16c7bb2cfdfb61d657d506c429924c0888f8003c8367d6701709d82e77 -->

- Help: pannello con banner liability, categorie e conteggi dei comandi caricati; `help (command)` apre la scheda navigabile. Gli errori di sintassi mostrano un pulsante Help. Il colore predefinito è bianco e si può cambiare con `ACCENT_COLOR`. Successi ed errori hanno colori dedicati.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:caa1a079aa7aaf45fb1bb9b1412fa680d7d6830784fc2cb0193cda8d349a4d74 -->

## Phase 2: Moderation

- `s` mostra gli ultimi messaggi eliminati; per saltare un brano usa `skip` o `next`.
- `ban <utente> [motivo] --time <durata>` programma lo sban; una durata va espressa ad esempio come `7d` o `2h`. Gli errori di salvataggio vengono segnalati.
- `automod config` mostra le configurazioni salvate di AutoMod e dei filtri aggiuntivi.

<!-- /coderabbit-ai-generated:v1 -->
kick, ban, unban, tempban (auto unban), softban, mute, unmute, warn, warnings, clearwarn, purge, cleanup, snipe, editsnipe, ghostping, lock, unlock, hide, unhide, slowmode, nick, ar, rr, role add/remove, rolecreate, roledelete, roleinfo, roleicon, list (boosters/bots/bans/roles/inrole), autorole, channel (create/rename/move/topic), delete (channel/role/emoji)

## Phase 1 mein kya hai
- Prefix `,` + mention, `prefix`, `prefix set`, `setprefix`
- Mention reply embed ("liability here!")
- Server join par welcome message (bot add karne wale ko DM)
- Help panel (Components V2) — saari 23 categories dropdown mein, `help <command>` detail embed
- Security: antinuke (enable/disable/config/status/reset), whitelist, extraowner + live protection
<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:0676346b12565d930994e7505c46933829f58e3023c5c04af9b12c8ebb6715cd -->

- Bot commands no longer require a Premium subscription; Discord and server permissions still apply.

<!-- /coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:02ba6382290b25c8334a4ac52c267e54d6840212b7f84a6b3e6b36d694e2639c -->

### Capture di messaggi e layout

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:c0941ad886bda3c5c2c56437462f4ccc3ff0cc80c5eb51c337e7acb6716b890b -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:7f1fcb8683eb8b567373f97c0cc3e7ab48992d0651a7ef09fefeb56a8f54fa56 -->

Il proprietario del bot può usare `,capture start <ID bot>` nel canale di prova. Per un prefisso diverso da quello di Liability, usa `,capture start <ID bot> <prefisso>`. <!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:ea0654f6f3bb8d7679f347fea2040233a73dd881588e1f88b1178556ab667a40 -->

Esegui tu i comandi del bot osservato: Capture salva automaticamente il nome del comando. Per includere anche gli argomenti, imposta `CAPTURE_RECORD_COMMAND_ARGUMENTS=true` e riavvia il bot; gli argomenti possono contenere dati sensibili. I comandi `dev` e `devjsk` sono esclusi: usa `capture mark` per annotare manualmente quelli del bot osservato.

<!-- /coderabbit-ai-generated:v1 --> Usa `,capture mark <azione>` per annotare una pressione di pulsante o un altro passaggio. Per salvare lo stato attuale di un messaggio pubblico ancora visibile nel canale, usa `,capture snapshot <ID o link messaggio>` durante una sessione attiva. Lo snapshot non recupera gli stati precedenti.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 --> <!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:5ef3573f8986494df1e12c76e078afc29b6deb9d65f6ac3f47c6fef9afb92113 -->

`,capture status` mostra lo stato e `,capture list` elenca le sessioni recenti; `,capture stop` interrompe

<!-- /coderabbit-ai-generated:v1 --> e `,capture resume [ID]` riprende nella stessa stanza. <!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:e0cf84918795a5d93bbf71a79cd9cc15057111ec151ee6f50974c98d36b6ca93 -->

`,capture export [ID]` invia al proprietario uno ZIP in DM dopo aver fermato la sessione

<!-- /coderabbit-ai-generated:v1 -->; `,capture delete [ID]` elimina una raccolta fermata dopo conferma.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:3632052fc3edc8c47077df137d8482e165d7c959249376a84835fc2e4f251183 -->

La raccolta registra i dati grezzi dei messaggi pubblici del bot scelto, compresi componenti non riconosciuti dalla libreria, modifiche, cancellazioni e tue reazioni. Scarica emoji personalizzate, sticker e altri media accessibili dal CDN Discord. Nello ZIP, `events.json` contiene gli eventi, `timeline.json` collega i comandi alle risposte e indica quando il collegamento è soltanto probabile; `emojis.json` elenca nomi, ID e file delle emoji; `missing-media.json` segnala i file non recuperati. Un nuovo export di una sessione precedente prova anche a recuperare le emoji presenti nei vecchi eventi, ma non può ricostruire dati che non erano stati registrati.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:d6b828e22a6de01886110591fd38720876464e45b0fe14638dcbf0b0ee0be4ab -->

Discord non invia a Liability i clic sui pulsanti di altre applicazioni né le loro risposte private: esegui tu le interazioni e usa `capture mark` per annotarle. Per conservarne uno screenshot o descriverle, allega uno screenshot al comando `,capture note <descrizione>` durante la registrazione. La nota sarà indicata come materiale fornito dal proprietario; gli allegati sono soggetti ai limiti dei media. Il bot registra le tue reazioni ai messaggi catturati. Sono richiesti Message Content Intent e permessi per visualizzare il canale e la cronologia, sia per il proprietario sia per il bot.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:63b37c01849acdb18f45364ba5b2915730217a0f0db1215d8c862d56880e1438 -->

Le sessioni si fermano a 3.000 eventi o 3 MB di dati JSON; i media sono limitati a 4 MB ciascuno e 4 MB complessivi. `capture status` mostra i limiti e `manifest.json` segnala interruzioni o messaggi vuoti. I download interrotti vengono riprovati prima del successivo export. I dati sono nel database SQLite del bot: su Railway occorre un volume persistente per conservarli dopo un deploy. Il database e lo ZIP possono contenere i tuoi comandi, inclusi gli argomenti, testo e URL dei messaggi catturati.

<!-- /coderabbit-ai-generated:v1 -->

## Emojis
`utils/emojis.py` mein apne custom emoji IDs daalo.

<!-- /coderabbit-ai-generated:v1 -->
