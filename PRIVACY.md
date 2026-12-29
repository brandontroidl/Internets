# Privacy notice

**Effective date:** 2026-12-29
**Applies to:** Internets IRC bot 6.1.0 (`config.py __version__`)

This document describes what the Internets bot software records, what it sends
to third parties, how long it keeps things, and what a user can erase. It
describes **software behaviour**, verified against the source in this
repository. It is not a legal guarantee, a contract, or a compliance
certification, and it does not claim conformance with any privacy statute. If
you run this bot, the mapping from this behaviour onto your legal obligations
is yours to make.

Two audiences:

- **IRC users** - people who talk in a channel where the bot sits, or who run
  its commands. Read "What the bot records about you", "What leaves the
  machine", and "Your controls".
- **Operators** - whoever runs the bot process. The bot is self-hosted
  software, so **you** are the party responsible for the data it holds. Read
  "If you operate this bot".

The engineer-facing retention specification, with per-file defaults and
verification steps, is [docs/data-retention.md](docs/data-retention.md).

---

## Read this first if you are installing the bot

The shipped `config.ini.example` autoloads 71 modules. Seven of them keep their
own store of user data: `seen`, `tell`, `notes`, `remind`, `steam`, `claude`,
`chatbot`. `location`
keeps no file of its own but writes your saved location through the core store.
`linktitle` persists nothing, and logs only the site a link points to. The `privacy` module is in that list, so the erasure
commands are available on a template install; a `config.ini` created from an
earlier copy of the template may not have it.

If your `config.ini` predates that, add `privacy` to `[bot] autoload` before
putting the bot on a live network. Without it the bot collects this data and
offers no `.privacy`, `.forgetme`, `.optout` or `.optin`.

---

## What the bot records about you

All of it is plain files in the bot's working directory. There is no database
and nothing is sent to a central service operated by this project. Every file
below is written 0600 (owner-only).

| What | Why it is kept | Where it lands |
| --- | --- | --- |
| Nick, hostmask, first/last seen, per channel | Channel presence, so admin tools and `.privacy` can answer about you | `users.json` |
| The services account or `user@host` that saved data under your nick | So nobody else using the nick can read or erase it | `identity.json` |
| Last activity plus up to 60 characters of context | Answers `.seen <nick>` | `seen.json` |
| Your saved weather location | So a weather command works with no argument | `locations.json` |
| Messages you left for someone offline | Delivered when the recipient next speaks | `tells.json` |
| Your personal notes | Recalled by `.notes` | `notes.json` |
| Your pending reminders | Fired at the time you asked for | `reminders.json` |
| Your registered Steam ID | So `.steam` works with no argument | `steamids.json` |
| The last 100 lines of each AI-enabled channel, yours included | Recaps, chime-ins, and `.scheck` | `claude.json` |
| Facts you asked the bot to remember, your timezone, personas | Used in the bot's replies to you. Only you, whoever holds your nick, and the bot's admins can list them | `claude.json` |
| The last 100 lines of each channel where the chatbot is on | Context for its replies | `chatbot.json` |
| How many days since the bot last saw you, if you have saved data | So data of people who left is deleted | `identity.json` |
| Your opt-out | So it is honoured until you undo it | `identity.json` |
| Shadow-ban entries (set by an admin) | Moderation: your commands are then silently ignored | `shadow_bans.json` |
| Admin actions (and op kicks via `.skick`/`.skban`), with the actor's nick and hostmask | Tamper-evident accountability for privileged commands | `audit.log` |
| Every command you run, with your nick, hostmask, and the text you passed it | Operational logging | `internets.log` |
| Other application log lines, some carrying user data | Operational logging | `internets.log` |
| Every IRC line in and out, if the operator enabled it | Protocol debugging | `[logging] debug_file` |

### Channel presence tracking (`users.json`)

`store.py - Store.user_join()` records one row per nick per channel holding
your nick, your **hostmask** (which usually embeds your username and your host
or your network's cloak), a first-seen timestamp, and a last-seen timestamp.

A row is created or refreshed when the bot observes you JOIN a channel it is
in, or send a message to that channel. `user_part()` and `user_quit()` refresh
the last-seen stamp. NAMES replies are deliberately not used, so merely being
listed in a channel does not create a row - the bot has to see you act.

This tracking is part of the bot core. It runs whether or not the `privacy`
module is loaded, and `.optout` does **not** stop it (see "Your controls").

### Last-seen tracking (`seen.json`, module `seen`)

`modules/seen.py - SeenModule._record()` keeps one entry per nick: the nick, a
Unix timestamp, the event type (`PRIVMSG`, `JOIN`, `PART`, `QUIT`, `NICK`), the
channel, and a `detail` field capped at 60 characters
(`modules/seen.py _DETAIL_MAX`).

For a channel message, `detail` is **the first 60 characters of what you said**.
For a part or quit it is your reason text. For a nick change it is the other
nick. Private messages to the bot are not recorded. The bot's own nick is
skipped. If you have opted out, nothing is recorded and any existing entry is
deleted at the next flush.

### Saved location (`locations.json`, module `location`)

`.regloc` stores the **raw string you typed**, keyed by nick
(`store.py - Store.loc_set()`). `.myloc` and `.regloc` reply into the channel
you ran them in, so running them in a channel shows your location to that
channel.

### Messages, notes, reminders

- **`tells.json`** (`modules/tell.py`) - sender nick, recipient nick, message
  text up to 350 characters, timestamp. Limits: 10 pending per recipient, 5 per
  sender.
- **`notes.json`** (`modules/notes.py`) - your nick, note text up to 200
  characters, timestamp. Limit 20 notes.
- **`reminders.json`** (`modules/remind.py`) - id, your nick, the channel you
  set it in, the reminder text, due time, creation time. Limit 10 pending, lead
  time between 30 seconds and 30 days.

### Steam registration (`steamids.json`, module `steam`)

`.regsteam` stores your lowercased IRC nick against a SteamID64. That is a link
between two identity namespaces and is the most directly identifying record the
bot keeps by consent.

### Chatbot (`chatbot.json`, module `chatbot`)

In channels where it is switched on, the last 100 lines (48 hours) are kept and
the last 20 are sent with each call to the one provider the operator chose:
Anthropic, OpenAI, xAI, Moonshot AI, DeepSeek, Google, Mistral, OpenRouter (which
passes them to another model host), or a server the operator names. `.optout` stops recording your lines and
`.forgetme` erases them.

### Claude chat (`claude.json`, module `claude`)

When the `claude` module is loaded and has an API key, it keeps:

- **A channel backlog.** The last 100 lines said in each channel where AI chat
  is on, up to 48 hours old: timestamp, nick, and text, including `/me`
  actions and the bot's own replies. This is passive: you are recorded by
  talking in the channel, not by using the bot. Command lines are not
  recorded, and neither are lines from opted-out nicks. A channel op can turn
  it off for a channel with `.ai off`, and the operator can exclude channels
  and nicks in `[claude]`.
- **Facts you asked it to remember** (`Internets: remember ...`): up to 50 per
  nick, 300 characters each, kept until you remove them.
- **Your timezone and 12/24-hour preference**, if you told it.
- **Personas**: style text someone set for a channel or for a nick, up to 200
  characters each.
- **In memory only**, lost on restart: your last 12 messages with the bot in
  each channel, dropped after 30 idle minutes, and the host part of your
  hostmask as last seen (used by `.skban`).

### Shadow bans (`shadow_bans.json`)

An admin running `.shadow-ban <nick> [reason]` stores your lowercased nick and
the free-text reason they typed. This is an operator moderation record. It is
**not** reachable by `.forgetme`.

### Admin audit trail (`audit.log`)

`audit_log.py - AuditLog.record()` appends a hash-chained record for each
privileged action, holding the acting admin's nick and hostmask (or a channel
op's, for `.skick` and `.skban`), the action,
its arguments, and the chain hashes. Records are append-only by design: erasing
one breaks verification. `.say` and `.act` records include the message text the
admin sent. If you are not an admin, your nick can still appear here inside the
`args` of an action taken about you, for example a shadow-ban.

### The application log (`internets.log`)

The bot's own log carries user-derived data at INFO level. The broadest source
is the command dispatcher, so read that one first:

- **Every command you run is logged.**
  `internets.py - IRCBot._handle_privmsg()` writes one INFO line per accepted
  command holding the command name, the argument you typed, your nick, your full
  hostmask, and the channel it came from or `(PM)`. The argument is replaced
  with `[REDACTED]` for `.auth`, `.deauth`, `.pwn`, `.tell`, `.notes`, `.remind`
  and `.regloc`. For every other command it is logged, after
  `sender.py - redact_secrets()` masks text following a word such as `IDENTIFY`
  or `PASS`. That includes a place typed after `.weather` and a question asked
  with `.claude` or `.chat`.
- `modules/linktitle.py - LinkTitleModule.on_raw()` logs the site each link
  points to, without the rest of the link, the channel, or the nick.
- `modules/weather.py` logs the resolved place name, country, and
  latitude/longitude of every weather, alerts, history, and nowcast query. No
  nick is on those four lines, but they are timestamped alongside lines that
  carry one.
- `modules/channels.py` logs admin-requested joins and parts by nick, and the
  nick-to-channel pairs of its verification flow.
- `modules/privacy.py` logs `forgetme <nick>: removed [...]`, so the erasure
  request itself leaves a record naming you and what was deleted.

`internets.log` and its rotated copies are readable by the bot's user only
(mode 0600). Nothing purges them, and `.forgetme` does not reach them. Lines
written by a version before this one may hold more than the list above.

### The optional debug log (`[logging] debug_file`)

This one is off in the shipped template, and an operator can switch it on
without telling anyone. When `[logging] debug_file` is set to a path (or
`--debug-file` is passed), `botlog.py - _setup_logging()` adds a second
rotating file handler at DEBUG level **with no level filter attached**. The
main log only records DEBUG lines while debug is switched on; this file records
them always.

That matters because two DEBUG lines carry raw IRC traffic:
`internets.py - IRCBot.run()` logs every inbound line as `<< ...`, and
`sender.py - Sender._write_line()` logs every outbound line as `>> ...`. So the
debug file holds **every channel message, every private message to and from the
bot, and every command anyone runs**, not just the fraction other modules
choose to log. One regex masks the argument after a credential verb such as
`IDENTIFY`, on the inbound side through `internets.py - _redact_inbound()` and
on the outbound side through `sender.py - redact_secrets()`, and only for the
first match on a line. Nothing else is removed.

It rotates at the same size and depth as the main log, nothing purges it, and
`.forgetme` does not reach it.

### Held in memory only, lost on restart

Your current hostmask (`IRCBot._nick_hosts`), rate-limiter windows, the
geocoder result cache (24 hours, 1000 entries, holds the location strings
users queried), and `linktitle`'s URL dedup map, keyed by channel and URL with
a 300-second window. The 500 in that map is a cleanup trigger, not a limit:
crossing it sweeps out only the entries already older than the window, so the
map can hold more than 500 (`modules/linktitle.py - LinkTitleModule._mark()`).

---

## What leaves the machine

The bot is a relay between an IRC channel and public web APIs. Anything you
type into a networked command reaches a third party. The full verified
inventory of services, endpoints, and byte caps is in
[docs/integrations.md](docs/integrations.md). Summarised by what is sent:

| What is sent | Where it goes |
| --- | --- |
| A location string, then its coordinates | Nominatim, Zippopotam, weather providers |
| A URL you pasted in channel | The site itself, fetched automatically |
| An IP or hostname you asked about | DNS, RDAP, ip-api, and reputation feeds |
| Free-text queries you typed | Search, translation, and lookup APIs |
| What you say to the bot, and recent channel lines, with nicks | Anthropic (the `claude` module), or the provider the operator chose (the `chatbot` module) |
| Third-party account handles | Last.fm, Steam, Twitch, IdleRPG |
| The operator's contact identifier | Every outbound module request |

Specifics worth stating plainly:

- **Claude chat.** Talking to the bot (addressing it by nick, `.claude`,
  `.ask`) sends Anthropic your message, your nick, your saved facts, any
  persona set for you or the channel, and your recent turns with the bot.
  A recap request ("catch me up"), an unprompted chime-in, `.scheck`, and
  `.aitell` also send up to 100 lines of the channel backlog, which includes
  other people's nicks and messages. With web search on, Claude may query the
  web about the question. What Anthropic keeps is governed by Anthropic's
  terms, not by this bot.
- **Weather.** A `.w`, `.forecast`, `.alerts`, or similar command sends your
  location text to a geocoder (`nominatim.openstreetmap.org`, or
  `api.zippopotam.us` for postal codes), then sends the resulting
  latitude/longitude to whichever weather provider the dispatcher selects.
  Which provider that is depends on the operator's configuration and on live
  provider health, so the same query can reach a different company on a
  different day. 32 provider packages ship. **Twelve of them need no
  credential and register on a keyless install**: `currentuvindex`, `eccc`,
  `gdacs`, `metno`, `nasapower`, `nifc`, `noaa_coops`, `nws`, `openmeteo`,
  `pollendotcom`, `sunrisesunset`, `swpc`
  (`weather_providers/__init__.py - configure()`, and the `requires_key` flag
  on each provider class). The `[weather_providers] provider_priority` setting
  is an ordering preference, not an allowlist: `configure()` appends every
  unlisted provider after the listed ones, so leaving a provider out of it does
  not stop it registering. Each of the twelve is called for the capabilities it
  answers and is given your coordinates, with one exception verified here: the
  space-weather provider fetches two fixed global NOAA files and does the
  location match locally (`weather_providers/swpc/space_weather.py - fetch()`),
  so your coordinates are not in that request. `pollendotcom` goes further and
  reverse-geocodes your coordinates to a US ZIP through Nominatim before it
  queries.
- **Link titles.** With the `linktitle` module loaded, the bot fetches URLs
  posted in a channel it watches, with no command and no confirmation. The
  target site sees the request. It is not literally every URL
  (`modules/linktitle.py - LinkTitleModule._should_skip()`): at most the first
  three URLs in one message are considered, a fetch in a channel silences that
  channel for 3 seconds, the same URL in the same channel is skipped for 300
  seconds, and localhost-style hosts plus a list of image, audio, video,
  archive and document extensions are skipped outright. Messages that start
  with the command prefix are ignored. What is left is fetched without asking.
  For YouTube links it additionally queries YouTube's oembed endpoint, or the
  YouTube Data API if the operator configured a key. For New York Times,
  Reddit, X, Bluesky, TikTok, Vimeo and SoundCloud links it sends the URL to
  that site's own oEmbed endpoint. For AbuseIPDB user links it
  requests that user's public badge.
- **Network lookups.** `.ip`, `.rep`, `.dns`, `.whois`, `.asn`, `.headers`,
  `.ssl`, `.tcp`, `.down`, `.ipinfo` genuinely contact the target you name. The
  bot's own IP appears in that target's logs. `.ipinfo` and three other
  integrations use plaintext `http://`, so the query is visible to the network
  path.
- **The operator's contact identifier.** The `weather_user_agent` value is
  spliced into the `User-Agent` header of most outbound module requests. It
  identifies the operator, not the user. It can be any
  name and need not contain an address; blank, location lookups send the bot's own
  name.
- **`.pwn` sends almost nothing.** `modules/secinfo.py - _pwn_sync()` hashes the
  password locally and sends only the **first five hex characters** of the SHA-1
  digest, so the password and the full hash never reach the breach service. The
  command also refuses to run in a channel. The log shows
  `[REDACTED]` in place of the password. Versions before 2026-08-16 logged it.

Things the bot does **not** send: the `.fx` conversion amount (only the
currency codes go, and the arithmetic is local), the `.qr` payload (the bot
builds a link and makes no request), and the full password or hash in `.pwn`. Your
nick goes only to the AI services above, with what was said. Lookup commands do not send it.

`.qr` has a second half worth knowing: the link the bot prints carries your
payload inside its query string, so anyone who opens that link hands the payload
to `api.qrserver.com`. The bot's restraint does not extend to the reader.

Everything already sent upstream is outside every control in this document.
`.forgetme` cannot recall it.

---

## How long things are kept

Defaults as shipped. An operator can change several of these, and one of them
can be switched off entirely. Full specification, including what verification
looks like, in [docs/data-retention.md](docs/data-retention.md).

| Data | Default retention |
| --- | --- |
| `users.json` rows | 90 days after last seen |
| Who a nick's data belongs to, and how many days since you were seen | Until your saved data is deleted, `.forgetme`, or an admin releases the nick |
| `seen.json` entries | 180 days |
| `tells.json` entries | 30 days, or until delivered |
| `reminders.json` | Until it fires or is cancelled |
| `locations.json` | Until you delete it, or 1 year without the bot seeing you |
| `notes.json` | Until you delete it, or 1 year without the bot seeing you |
| `steamids.json` | Until you delete it, or 1 year without the bot seeing you |
| `claude.json` backlog | 100 lines per channel, 48 hours |
| `claude.json` facts, preferences, personas | Until you delete it, or 1 year without the bot seeing you |
| `chatbot.json` | 100 lines per channel, 48 hours |
| `shadow_bans.json` | Indefinite |
| `audit.log` | Indefinite; older parts, split off by size, 1 year |
| Damaged files set aside | 30 days |
| `internets.log` | 4 files of 5 MiB each; the 3 older ones 30 days at most |

Three carve-outs:

1. **An opt-out never expires.** Your nick stays on the list until you run `.optin` or
   `.forgetme`, because dropping it would quietly undo your choice. Your tracking rows
   expire like everybody else's.
2. **`seen` retention can be turned off.** `[seen] max_age_days = 0` disables
   pruning entirely (`modules/seen.py - _prune_stale()`). The shipped value is 180 days.
3. **The live audit log is never deleted.** It starts a new file at 5 MiB
   (`audit_log.py - _MAX_BYTES`), and the old one is deleted after a year.

---

## Your controls

All four commands come from the `privacy` module. Two of them are **PM-only**:
`.privacy` and `.forgetme` refuse to run in a channel
(`modules/privacy.py - PrivacyModule._require_pm()`), because answering in a
channel would publish the data the command exists to protect. Message the bot
directly for those: `/msg <botnick> .privacy`.

`.optout` and `.optin` work in a channel. Their reply is a NOTICE addressed to
you rather than a channel message, so running them in public does not echo your
data to the channel, but the command you typed is visible there like any other
line, and it is logged like any other line. None of the four is rate-limited;
see [docs/command-reference.md](docs/command-reference.md).

The command prefix shown here as `.` is configurable.

### `.privacy`

Privately shows what the bot holds about you: your saved location, your hostmask as the bot
sees it, every channel you are tracked in, who your data is tied to, your opt-out, and what
each module keeps, with how long it is kept (`modules/privacy.py - cmd_privacy()`).
`.privacy full` adds the contents: your notes, reminders, saved facts, personas, last activity,
and the messages you left that are not delivered yet.

It also names modules that are not loaded and damaged files that still mention you. It does not
list the logs, moderation records, or the text of messages waiting for you.

### `.optout` and `.optin`

`.optout` adds your nick to a list of opt-outs in `identity.json`
(`store.py - Store.set_opt_out()`). Verified against every consumer in the
repository, it does this:

- Another user cannot look up your saved location with `.w -n <yournick>`
  (`modules/weather.py`).
- The `seen` module stops recording you, answers "never seen" if someone asks,
  and deletes your existing entry at its next flush (`modules/seen.py`).

The `claude` and `chatbot` modules stop recording you, and delete your earlier channel lines
within a few minutes. Facts, your timezone and personas you set are not used while you are
opted out, and come back with `.optin`.

It does **not** stop core channel tracking. Rows keep accruing in `users.json`.
Opt-out limits disclosure; it does not stop
collection. `.forgetme` is the collection remedy.

If you change nick, the opt-out covers both names. `.optin` applies to the name
you use it under, so use it under each name if you want to undo both.

The list holds nothing but nicks, so `.optout` works even if the bot has never seen you.
You stay on it until you run `.optin` or `.forgetme`.

### Whose data it is

What you save belongs to you, not to your nick. The first time you use a personal
command, the bot ties the nick to your services account, or to your `user@host` if you
are not logged in. Anyone else on the nick is refused, and messages left for you wait.

- **Log in to services.** Then it works from any host, and the owner of the account with
  the same name as the nick can always get in.
- **Not logged in and your host changed?** You are refused too. Log in, or ask an admin
  to run `.release <nick>`.
- **Data saved before this existed** goes to the first person who uses the nick.
- **Not covered:** a reminder is still sent to whoever has the nick when it is due.

### `.forgetme`

`modules/privacy.py - cmd_forgetme()` erases, in this order: your saved
location, your opt-out bookkeeping, every `users.json` row for your nick
(hard-deleted immediately, not queued for the prune cycle), and then everything
each loaded module holds, by calling `BotModule.forget(nick)` on all of them.

Modules that implement erasure: `seen` (your entry), `tell` (both messages
queued **for** you and messages **you sent** to others), `notes` (all of them),
`remind` (all pending, and their timers are cancelled), `steam` (your
registration), `claude` (your facts, preferences, personas set for you, your
lines in every channel backlog, and your in-memory conversations), `chatbot`
(your lines in every channel backlog). Every other module returns 0 because it stores nothing about
you.

The answer comes after the files are written. If a file could not be written, or a module that
is not loaded still has records naming you, the bot tells you so instead of "deleted".

### What `.forgetme` does not reach

This list is verified, not cautionary boilerplate.

- **The application log.** `internets.log` holds one line per command you ever
  ran, with your nick, your hostmask, and, for most commands, the text you passed it; and
  the record of the `.forgetme` run itself. It is removed only when newer lines push it out.
  This is the largest gap in `.forgetme` by volume.
- **Rotated log segments.** `internets.log.1` through `.3` are outside every
  erasure path.
- **The debug log, if the operator turned it on.** Everything you said in a
  channel the bot sits in, and everything you sent it privately, is in that
  file verbatim.
- **The audit log.** `audit.log` and its rotated `audit.log.<stamp>` segments
  are append-only and hash-chained. If you are an admin, or used `.skick` or
  `.skban` as a channel op, your nick and hostmask are permanent there.
- **Quarantined files.** A state file that fails its integrity check is renamed
  to `<name>.json.corrupt.<timestamp>` and left in place with its contents
  intact. `.forgetme` tells you if one of them names you.
- **Shadow-ban entries.** `shadow_bans.json` is an operator moderation record
  and is untouched.
- **Anything already sent to a third party.** See "What leaves the machine".
- **Operator backups.** Whatever your operator's backup policy captured.

Two behavioural notes on `.forgetme` itself:

- It reports what it deleted. If nothing was stored, it says so.
- It replaces the backup copies of the core files as well, so they do not keep what was erased.

---

## If you operate this bot

You are running the software yourself, on your own machine, against your own
IRC network. Nothing in this project phones home, and the authors of this
repository hold none of your users' data. That means the decisions and the
responsibility are yours.

What you have to decide, at minimum:

1. **Whether to load the collecting modules at all.** `seen`, `tell`, `notes`,
   `remind`, `steam`, `claude`, and `chatbot` each keep their own file; `location` writes through
   the core store; `linktitle` keeps no file and logs only site names. All
   nine are opt-in per deployment. A bot with none of them loaded still tracks
   channel presence in `users.json`, which is core behaviour you cannot switch
   off from config.
2. **Whether to load `privacy`.** Add it to `[bot] autoload`. Without it your
   users have no way to see or erase what you hold. See the notice at the top.
3. **Retention windows.** `[bot] user_max_age_days` (default 90, floored at 1
   so a misconfiguration cannot wipe the dataset) and `[seen] max_age_days`
   (default 180, `0` disables pruning), and the four `[retention]` keys, where `0` keeps
   data forever.
4. **Log handling.** `internets.log` is readable by the bot's user only, holds
   data `.forgetme` cannot reach, and rotates by size only. It records most
   commands with the nick, host and argument. Decide how long you keep rotated
   segments and who can read them.
   Setting `[logging] debug_file` is a
   much larger decision than it looks: it records every IRC line in and out,
   permanently and regardless of the debug level, including private messages.
   Leave it unset unless you are debugging, and delete the file afterwards.
5. **Backups.** `.corrupt.*` files, rotated logs, and audit segments all
   carry the same personal data as the live files, all mode 0600.
   An erasure request does not reach your backups unless you make it.
6. **Telling your users.** Publish, somewhere your users can find it, who
   operates this bot and how to contact you. This document cannot do that for
   you.
7. **Admin discipline.** `.fingerprint <nick>` assembles a cross-referenced
   profile of one user from hostmask, channels, `seen`, `tells`, `notes`, and
   audit mentions, and each use is written to
   the audit log. Decide who holds admin.

Operational detail for all of the above is in
[docs/state-and-persistence.md](docs/state-and-persistence.md),
[docs/logging-and-auditing.md](docs/logging-and-auditing.md), and
[docs/data-retention.md](docs/data-retention.md).

---

## Questions, corrections, complaints

**About the software** - how it behaves, a bug in this document, a data path
that is not described here: open an issue at
<https://github.com/brandontroidl/Internets/issues>. Security-sensitive reports
should follow `SECURITY.md` at the repository root instead of the public
tracker.

**About a specific bot on a specific network** - what a particular operator
holds about you, or a request to erase it: contact **that operator**. This
project does not run any bot instance, cannot see any instance's data, and
cannot act on a request about one. Operators: publish your own contact route,
because there is no address in this document that reaches you.

---

## Status of this document

Every claim above was checked against the source in this repository, and each
one names the symbol it came from so you can check it too. Open limits are in
[docs/known-issues.md](docs/known-issues.md).

This notice covers the software as published. It says nothing about what any
particular operator does with it.
