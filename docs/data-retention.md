# Data retention specification

Normative, per-datum retention for every piece of user-derived data the bot
writes. This page is the reference an operator answers an erasure request from
and the one a maintainer updates when a module starts storing something new.

The user-facing companion is [the privacy notice](privacy.md), which is
`PRIVACY.md` at the repository root and describes the same behaviour in plain
language. Where the two disagree, this page and the source win. The file-level lifecycle (atomic write,
checksum envelope, quarantine, flush cadence) is in
[state-and-persistence](state-and-persistence.md); the two log streams are in
[logging-and-auditing](logging-and-auditing.md).

Every value below was read from source, not from a comment or a changelog
entry. Symbols are given so each row can be re-checked.

## Who is responsible

- **The operator** of each bot decides what is collected and how long it is kept, and answers
  requests. The project runs no bot and holds no data.
- **The user** can see (`.privacy`, `.privacy full`), limit (`.optout`) and erase (`.forgetme`)
  what is stored under their nick.
- **The author of a module** answers for its rows here, its `forget()` and its `held()`.

`tests/test_data_governance.py` fails when a file or a module that stores something is missing
from a table below, cannot be erased, or is not shown by `.privacy`.

## Scope and conventions

- "Default" means the value that applies with the shipped
  `config.ini.example`. Several keys the code reads are absent from that
  template, so their built-in default is the effective one; those are marked.
- Nick keys are lowercased in every store. A verification grep must lowercase
  the nick.
- All paths are relative to the process working directory at start. See
  [state-and-persistence](state-and-persistence.md) for why that matters.
- "Reached by `.forgetme`" means `modules/privacy.py - cmd_forgetme()` erases
  it, directly or through `BotModule.forget()`.

The four tables below are keyed on the same datum names and are meant to be
read together. They are split rather than merged because a single wide
table overflows the PDF build.

## Table A: what and where

| Datum | Owner | File |
| --- | --- | --- |
| User-tracking row | `store.py - Store.user_join()` | `users.json` |
| Opt-out | `store.py - Store.set_opt_out()` | `identity.json` |
| Saved location | `store.py - Store.loc_set()` | `locations.json` |
| Days not seen | `store.py - Store.count_day()` | `identity.json` |
| Nick owner | `store.py - Store.owns()` | `identity.json` |
| Channel rejoin list | `store.py - Store.channels_save()` | `channels.json` |
| Seen entry | `modules/seen.py - SeenModule._record()` | `seen.json` |
| Tell | `modules/tell.py - TellModule.cmd_tell()` | `tells.json` |
| Note | `modules/notes.py - NotesModule._do_add()` | `notes.json` |
| Reminder | `modules/remind.py - RemindModule.cmd_remind()` | `reminders.json` |
| Steam registration | `modules/steam.py - cmd_regsteam()` | `steamids.json` |
| Claude backlog line | `modules/_claude_state.py - ClaudeState.log_line()` | `claude.json` |
| Claude fact | `modules/_claude_state.py - ClaudeState.add_fact()` | `claude.json` |
| Claude preference | `modules/_claude_state.py - ClaudeState.set_pref()` | `claude.json` |
| Claude persona | `modules/_claude_state.py - ClaudeState.set_persona()` | `claude.json` |
| Chatbot backlog line | `modules/_claude_state.py - ClaudeState.log_line()` | `chatbot.json` |
| Shadow-ban entry | `internets.py - _save_shadow_bans()` | `shadow_bans.json` |
| Audit record | `audit_log.py - AuditLog.record()` | `audit.log` |
| Application log line | `botlog.py - _setup_logging()` | `internets.log` |
| Debug log, off by default | `botlog.py - _setup_logging()` | `[logging] debug_file` |
| Rotated app log | `logging.handlers.RotatingFileHandler` | `internets.log.1`..`.N` |
| Rotated audit segment | `audit_log.py - _rotate_if_oversize()` | `audit.log.<stamp>` |
| State backup | `store.py - Store._write()` | `<name>.json.bak` |
| Quarantined state | `store.py - Store._quarantine()` | `<name>.json.corrupt.<ts>` |
| Geocode cache | `modules/geocode.py` | memory only |
| URL dedup map | `modules/linktitle.py` | memory only |
| Claude conversation | `modules/_claude_state.py - Conversations.append()` | memory only |
| Claude host cache | `modules/claude.py - ClaudeModule.on_raw()` | memory only |
| Hostmask cache | `internets.py - IRCBot._nick_hosts` | memory only |

Contents per datum:

- **User-tracking row** - `nick`, `hostmask`, `first_seen`, `last_seen`,
  keyed channel then nick. Written on observed JOIN and on channel
  PRIVMSG (`internets.py` membership and PRIVMSG handlers). NAMES/353 is
  deliberately not a source.
- **Seen entry** - `nick`, `ts`, `event`, `channel`, `detail`. `detail` is the
  message body, part/quit reason, or nick-change target, truncated to
  `modules/seen.py _DETAIL_MAX` (60) and passed through `strip_ctrl` at record
  time. Channel PRIVMSG only; PMs to the bot are not recorded.
- **Tell** - `from`, `to`, `msg` (<= 350 chars), `ts`. Caps: 10 per recipient
  (`_MAX_TELLS_PER_RECIPIENT`), 5 per sender (`_MAX_TELLS_PER_SENDER`).
- **Note** - `text` (<= 200 chars, `_MAX_LEN`), `ts`, keyed by nick. Cap 20
  (`_MAX_NOTES`).
- **Reminder** - `id`, `nick`, `channel`, `msg`, `due_ts`, `created_ts`. Cap 10
  per nick (`MAX_PER_NICK`), lead time 30 s to 30 days (`MIN_LEAD_SECONDS`,
  `MAX_LEAD_SECONDS`).
- **Steam registration** - lowercased nick to SteamID64 string.
- **Claude backlog line** - `[ts, nick, text]` per channel line, text <= 400
  chars after `strip_ctrl`. Every non-command line in a channel with AI chat on,
  from any nick not opted out and not in `[claude] banned_nicks`, plus the
  bot's own replies. Cap 100 lines per channel (`BACKLOG_LINES`).
- **Claude fact** - free text <= 300 chars (`MAX_FACT_LEN`), keyed by the
  lowercased nick that saved it. Cap 50 (`MAX_FACTS`).
- **Claude preference** - `tz` (IANA name) and `clock` (12 or 24) per nick.
- **Claude persona** - style text <= 200 chars (`MAX_PERSONA_LEN`) per channel,
  and per nick within a channel.
- **Shadow-ban entry** - lowercased nick plus operator-supplied reason text.
- **Audit record** - `v`, `ts`, `actor`, `host`, `action`, `args`, `prev_hash`,
  `this_hash`. `actor` and `host` are the admin's nick and hostmask; a
  non-admin's nick can appear inside `args`.

## Table B: retention and pruning

| Datum | Default retention | Prune trigger |
| --- | --- | --- |
| User-tracking row | 90 days since `last_seen` | `Store._prune_users()` on each dirty users flush |
| Opt-out | Unbounded | Never pruned; exempt by design |
| Nick owner | With that person's saved data, else unbounded | `retention.py`, `.forgetme`, `.release <nick>` |
| Days not seen | As long as the nick has saved data | `Store.count_day()`; back to 0 when they are seen |
| Saved location | 365 days not seen | `retention.py`, `.delloc`, `.forgetme` |
| Channel rejoin list | Unbounded | Replaced wholesale each save |
| Seen entry | 180 days | `_prune_stale()` at load and each flush |
| Tell | 30 days or delivery | `_expire_locked_unsafe()` at load, save, lookup |
| Note | 365 days not seen | `retention.py`, `.notes del`, `.notes clear`, `.forgetme` |
| Reminder | Until fire or cancel | `_fire()`, `.remind-cancel`, `.forgetme` |
| Steam registration | 365 days not seen | `retention.py`, `.regsteam` overwrite or `.forgetme` |
| Claude backlog line | 48 h, 100 lines per channel | `ClaudeState.prune()` at load and each 60 s flush; `.claudereset channel` |
| Claude fact | 365 days not seen | `retention.py`, `forget ...` to the bot, `.forgetme` |
| Claude preference | 365 days not seen | `retention.py`, Overwrite or `.forgetme` |
| Claude persona | 365 days not seen | `retention.py`, `reset personality`, `.forgetme` |
| Claude conversation | 30 idle minutes, 12 messages | Expiry, `.claudereset`, restart |
| Chatbot backlog line | 48 h, 100 lines per channel | Same as the Claude backlog |
| Shadow-ban entry | Unbounded | `.shadow-unban` only |
| Audit record | Unbounded in the live file | Rotates at 5 MiB, then see below |
| Application log line | 4 files x 5 MB | Size rollover discards the oldest |
| Debug log, off by default | Same as the application log | Size rollover discards the oldest |
| Rotated app log | 30 days, or rollover past `backup_count` | `retention.py`, or size |
| Rotated audit segment | 365 days | `AuditLog.expire_rotated()`; one that does not verify is kept |
| State backup | Until next successful write | Overwritten, never deleted |
| Quarantined state | 30 days | `retention.py` |
| Geocode cache | 24 h, 1000 entries | TTL and LRU eviction; lost on restart |
| URL dedup map | 300 s per entry | `_DEDUP_TTL`, swept once the map passes 500; lost on reload |
| Claude host cache | Session, 2000 nicks | Oldest dropped; lost on restart |
| Hostmask cache | Session | Dropped on the nick's QUIT, and on restart |

Config keys behind the tunable values:

| Key | Default | Effect |
| --- | --- | --- |
| `[bot] user_max_age_days` | 90 | `users.json` age cutoff |
| `[seen] max_age_days` | 180 | `seen.json` age cutoff |
| `[logging] max_bytes` | 5242880 | App log rollover size |
| `[logging] backup_count` | 3 | Rotated app log copies kept |
| `[retention] saved_data_days` | 365 | Saved data, after this many days without seeing the person |
| `[retention] rotated_log_days` | 30 | Rotated app and debug logs |
| `[retention] damaged_file_days` | 30 | Files set aside as `.corrupt.<ts>` |
| `[retention] audit_segment_days` | 365 | Rotated audit segments |

All of these keys are in `config.ini.example`. Zero means different things: for
`[bot] user_max_age_days` it is raised to 1 day, for `[seen] max_age_days` it
turns pruning off, and for `[logging] max_bytes` it turns rotation off, so the log
grows without limit. For every `[retention]` key it means keep forever.

How the `[retention]` limits work (`retention.py - sweep()`, once an hour):

- **Days are counted, not worked out from dates.** Each day the bot runs and is in a channel
  adds one for everybody with saved data it has not seen. Time off does not count, and a
  wrong system clock cannot expire everybody at once. Counting starts at the first run of a
  version that has this, so nothing saved is deleted in its first year.
- **Being seen** is speaking, joining, leaving, quitting, changing nick, sending the bot a
  private message, or simply being in a channel with it. It goes by nick.
- **Only loaded modules count and delete.** Data of a module that is not loaded stays, and its
  count starts again when it is loaded.
- **Files are deleted only on a day that follows a counted one within a week**, so never on
  the first day or right after a jump of the clock.

Hardcoded values with no config key: the tell TTL (`_TTL_SECONDS`, 30 days),
the audit rotation threshold (`audit_log.py _MAX_BYTES`, 5 MiB), the seen
detail cap, and every per-user count cap in Table A.

## Table C: erasure and verification

| Datum | Reached by `.forgetme` | Verify by |
| --- | --- | --- |
| User-tracking row | Yes, `Store.user_purge()` | Read `users.json` |
| Opt-out | Yes, `Store.user_purge()` | Read `identity.json` |
| Saved location | Yes, `loc_del()` | Read `locations.json` |
| Days not seen | Yes, `Store.release()` | Read `identity.json` |
| Nick owner | Yes, `Store.release()` | Read `identity.json` |
| Channel rejoin list | N/A, no user data | - |
| Seen entry | Yes, `SeenModule.forget()` | Read `seen.json`, written at once |
| Tell | Yes, both directions | Read `tells.json`, written at once |
| Note | Yes, `NotesModule.forget()` | Read `notes.json`, written at once |
| Reminder | Yes, timers cancelled too | Read `reminders.json`, written at once |
| Steam registration | Yes, `SteamModule.forget()` | Read `steamids.json` |
| Claude backlog line | Yes, `ClaudeModule.forget()` | Read `claude.json`, written at once |
| Claude fact | Yes, `ClaudeModule.forget()` | Read `claude.json`, written at once |
| Claude preference | Yes, `ClaudeModule.forget()` | Read `claude.json`, written at once |
| Claude persona | Yes, `ClaudeModule.forget()` | Read `claude.json`, written at once |
| Claude conversation | Yes, `ClaudeModule.forget()` | Not inspectable at runtime |
| Chatbot backlog line | Yes, `ChatbotModule.forget()` | Read `chatbot.json`, written at once |
| Shadow-ban entry | **No** | `.shadow-list`, or read the file |
| Audit record | **No**, append-only by design | `.audit`, or read `audit.log` |
| Application log line | **No** | Search `internets.log` for the nick |
| Debug log, off by default | **No** | Search the file for the nick |
| Rotated app log | **No** | Search `internets.log.*` |
| Rotated audit segment | **No** | Search `audit.log.*` |
| State backup | Yes, `Store.flush_erased()` | Search `*.json.bak` |
| Quarantined state | **No**, but the user is told which files | Search `*.json.corrupt.*` |
| Geocode cache | No, but expires in 24 h | Not inspectable at runtime |
| URL dedup map | No, but expires in 300 s | Not inspectable at runtime |
| Claude host cache | Yes, `ClaudeModule.forget()` | Not inspectable at runtime |
| Hostmask cache | No, cleared on QUIT | `.privacy` shows the invoker's own |

Verification procedure for a live instance:

1. Run `.forgetme` from the affected nick, in a PM to the bot.
2. Read the answer. It comes after every file is written, and names what could not be
   erased: failed writes, modules that are not loaded, and damaged copies.
3. Read each JSON file and confirm the lowercased nick is absent as a key.
   `tells.json` additionally needs a scan of every entry's `from` field, since a
   message the nick sent is stored under the recipient's key.
4. Confirm `users.json` no longer carries the nick in any channel, and that
   `identity.json` has it neither under `owners` nor in `opted_out`.
5. Search `internets.log`, its rotated copies, `audit.log` and its segments, and
   `*.json.corrupt.*` separately. These are outside the
   erasure path; if the request requires them to be cleared, that is a manual
   operator action.

## Table D: class and disclosure

Who can see each datum through the bot, and whether it goes to another service. The operator
can read every file. Personal means every class except "Not personal".

| Datum | Class | Who can see it | Leaves the machine |
| --- | --- | --- | --- |
| User-tracking row | Identity | The person; admins (`.users`, `.fingerprint`) | No |
| Opt-out | Preference | The person | No |
| Saved location | Location | The person; anyone by `.w -n`, unless opted out | Yes: geocoder, weather services |
| Days not seen | Behaviour | Nobody | No |
| Nick owner | Identity | The person | No |
| Channel rejoin list | Not personal | Admins | No |
| Seen entry | Behaviour | Anyone by `.seen`, unless opted out; admins | No |
| Tell | Message | Sender and recipient; the channel it is delivered in, unless left by PM | No |
| Note | Message | The person; admins see the count | No |
| Reminder | Message | The person; the channel it was set in | No |
| Steam registration | Identity | The person; anyone by `.steam <nick>` | Yes: Steam |
| Claude backlog line | Message | People in that channel, through recaps; ops by `.scheck` | Yes: Anthropic |
| Claude fact | Message | The person; admins by PM | Yes: Anthropic, when that person asks |
| Claude preference | Preference | The person | Yes: Anthropic, when that person asks |
| Claude persona | Preference | The person; the channel, by its effect | Yes: Anthropic |
| Chatbot backlog line | Message | People in that channel, through replies | Yes: the configured AI provider |
| Shadow-ban entry | Moderation | Admins | No |
| Audit record | Accountability | Admins | No |
| Application log line | Operational | Operator only | No |
| Debug log, off by default | Message | Operator only | No |
| Rotated app log | Operational | Operator only | No |
| Rotated audit segment | Accountability | Operator only | No |
| State backup | Same as the original | Operator only | No |
| Quarantined state | Same as the original | Operator only | No |
| Geocode cache | Location | Nobody | No |
| URL dedup map | Behaviour | Nobody | No |
| Claude conversation | Message | The person | Yes: Anthropic |
| Claude host cache | Identity | Nobody; used by `.skban` | No |
| Hostmask cache | Identity | The person; admins | No |

## Unbounded retention

Every row marked "Unbounded" in Table B grows without limit unless an operator
intervenes. Called out individually because each is a different decision:

- **The opt-out.** A nick in the `opted_out` list of `identity.json` has no expiry, because
  expiring it would resume tracking a user who asked the bot to stop. Only `.optin` and
  `.forgetme` remove it. The user's tracking rows are pruned as usual.
- **`shadow_bans.json`.** Moderation state. No expiry, no review prompt, and no
  record of when the ban was set: the file stores the nick and the reason only.
- **The live `audit.log`.** Append-only and hash-chained. Deleting a record breaks `verify()`,
  which is the point. A rotated segment is deleted after 365 days, which is recorded as an
  `audit_expire` action. A segment that does not verify may be evidence, so it stays.
- **`<name>.json.bak`.** Bounded to one generation per file, but never deleted. `.forgetme`
  replaces the backups of the core files, so what was erased is not left in them.

## Controls that can be disabled or neutralised

Each of these is a retention or protection mechanism that a configuration value
can switch off. Treat a deployment that sets any of them as having made an
explicit decision, and record it.

| Setting | Value that disables | Consequence |
| --- | --- | --- |
| `[seen] max_age_days` | `0` or negative | `seen.json` never prunes |
| `[logging] max_bytes` | `0` | App log never rotates, grows unbounded |
| `[logging] backup_count` | `0` | No rotated copies retained |
| any `[retention]` key | `0` | That data is kept forever |
| `[bot] autoload` | omit `privacy` | No `.forgetme` for users |

Detail:

- **`[seen] max_age_days = 0`.** `modules/seen.py - _prune_stale()` returns
  early on `self._max_age_days <= 0`, so retention is off, not shortened. A
  non-integer value falls back to 180 rather than to 0, so the failure mode of
  a typo is safe.
- **`[bot] user_max_age_days` cannot be disabled.** `store.py - Store.__init__`
  applies `max(1, user_max_age_days)`, so `0` becomes 1 day rather than "prune
  everything now". This is the one retention control that fails safe in both
  directions, and the asymmetry with `[seen]` is worth knowing.
- **`[logging] max_bytes = 0`.** `botlog.py` passes the value straight to
  `logging.handlers.RotatingFileHandler`, whose documented behaviour is never
  to roll over when `maxBytes` is 0. The log then grows without limit, and
  since nothing purges it, so does the user data in it.
- **Omitting `privacy` from autoload.** The shipped template lists `privacy`
  next to the collecting modules, but a deployment
  whose `config.ini` predates that change still runs collection with no
  erasure command.

## Logs, backups, and quarantine

These hold user data that `.forgetme` does not reach, except the backups of the core
files. An
erasure request that must cover them is a manual operator procedure.

**`internets.log`.** Verified INFO-level sites that write user-derived data:

| Symbol | What it writes |
| --- | --- |
| `internets.py - _handle_privmsg()` | every command: name, argument (`[REDACTED]` for the private ones), nick, hostmask, channel or `(PM)` |
| `internets.py - _handle_membership()` | `event=account_change nick=<nick> account=<account>` |
| `modules/linktitle.py` | the site of each link, without nick or channel |
| `modules/weather.py` (4 sites) | resolved place, country, lat/lon |
| `modules/channels.py` | admin nick with requested channel |
| `modules/privacy.py` | nick and what `.forgetme` deleted |

The first row is the broadest by volume. The arguments of `.auth`, `.deauth`, `.pwn`, `.tell`,
`.notes`, `.remind` and `.regloc` are replaced with `[REDACTED]`; every other argument is logged,
from PMs as well as channels, after `sender.py - redact_secrets()`. The weather sites carry no nick, but they are
timestamped alongside lines that do. The `privacy` site means the erasure
request itself is logged where the erasure cannot reach.

The log and its rotated copies are mode 0600.

`sender.py - redact_secrets()` masks credentials in log output. It matches
credential verbs, not personal data, so it does nothing for any row above.

**Rotated app logs.** `internets.log.1` through `.backup_count`. Discarded only
by further rollover, or 30 days after their last line. The live log goes by size only, so on a
quiet bot it can hold lines older than that.

**Audit segments.** `audit.log.<UTC stamp>` with `-1`, `-2` and so on
added when two fall in the same second. `.health` checks every segment through
`AuditLog.verify_rotated()`, so an altered one is reported; a deleted one is not.
`.audit` and the record counter read only the live file.

**Backups and quarantine.** `<name>.json.bak` and
`<name>.json.corrupt.<unix-ts>` carry the same personal data as the live files.
Damaged files are deleted after 30 days. Recover what you need before that, or delete them
sooner once the live files are confirmed good.

**Operator backups.** Whatever the backup checklist in
[deployment](deployment.md) captures is outside every control here.

## Maintaining this specification

A module that stores anything about a user creates a retention obligation. The
work is not done when the data persists correctly; it is done when the data can
be erased, its lifetime is stated, and both facts are written down.

When adding or changing a module that stores user data:

1. **Override `forget(nick)`.** `modules/base.py - BotModule.forget()` returns
   0 by default, so a module that does not override it is silently outside
   `.forgetme` with no error and no warning. Mutate the store, persist it
   synchronously, and return the number of records removed. Model on
   `modules/tell.py - TellModule.forget()`, which is the only one that also
   erases records the nick **authored** rather than only those keyed to them -
   check whether yours has the same shape.
2. **Decide a retention default and implement it.** For data people save on purpose, override
   `saved_nicks()` and `[retention] saved_data_days` applies. If the answer is
   "unbounded", say so explicitly here rather than leaving the row blank. An
   unstated default is indistinguishable from an oversight.
3. **Give it a config key only if the value is a real deployment decision.** If
   you add one, add the section to `config.ini.example` as well, or it joins
   `[seen]` and `[tell]` as a key the code reads and no operator can find.
   Bound and floor the value so a `0` cannot silently disable a guard, the way
   `Store.__init__` floors `user_max_age_days`.
4. **Add a row to all four tables** and a contents bullet under Table A, with the same
   datum name in each. The test above fails until you do.
5. **Check the log sites.** Any `log.info` that names a nick, a location, a
   URL, or a message body adds a row to the "Logs, backups, and quarantine"
   table above and is data `.forgetme` cannot reach. Prefer DEBUG, or drop the
   identifier.
6. **Update [the privacy notice](privacy.md).** It is the document the bot points
   users at from `modules/privacy.py - cmd_privacy()`. A datum described here
   and absent there makes the user-facing notice incomplete.
7. **Override `held(nick, full)`**, so `.privacy` shows the data. The test fails if a module
   has `forget()` without it. Add the file to `modules/privacy.py - FILES` too.

## Related reading

- [privacy](privacy.md) - the user-facing notice (`PRIVACY.md`) built on this
  page.
- [state-and-persistence](state-and-persistence.md) - file lifecycle, atomic
  writes, quarantine, and backup.
- [logging-and-auditing](logging-and-auditing.md) - both log streams in detail.
- [integrations](integrations.md) - what leaves the machine, and to whom.
- [known-issues](known-issues.md) - what is still open.
- [internals/store](internals/store.md) - the three core datasets.
- [internals/modules/privacy](internals/modules/privacy.md) - the erasure
  command's implementation.
