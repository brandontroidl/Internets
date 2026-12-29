# Known issues

What is known and not fixed, then what was fixed and when. Each open entry gives the
symbol and what happens. A fixed entry keeps the number it had, because older commits
and pages refer to it.

---

## Open

- **An opt-out never expires** (item 18), because dropping it would start tracking the
  person again. `.optin` and `.forgetme` remove it. This is by design.
- **`.help all` takes about a minute to arrive.** It is 44 to 50 lines through a
  limiter that allows one line per 1.5 s. Other people's replies take turns with it.
- **Zero means different things in three retention settings** (item 17).
  `[bot] user_max_age_days = 0` is raised to 1 day, `[seen] max_age_days = 0` keeps
  records forever, and `[logging] max_bytes = 0` never rotates. The template says so.
- **The audit check starts afresh after a restart.** Someone who holds both
  `audit.log` and `audit.log.key` can cut the end off while the bot is stopped. A
  deleted rotated segment is never noticed. An off-host copy covers both.
- **The circuit breaker counts failures, not slowness.** A provider that answers
  slowly keeps its place. Its average is in `internets_provider_latency_ms`.
- **There is no histogram metric.** `metrics.py` has counters and gauges only.
- **A wheel does not carry `config.ini.example`.** Take it from the source tree or
  the sdist.
- **An existing `config.ini` keeps its own `autoload`.** If it predates the
  `privacy` module, add `privacy` to that line by hand.
- **Smaller notes on one file** are in the Findings section of that file's page under
  [internals](internals/index.md).

### Test gaps

- No test drives a raw IRC line through parsing, dispatch, a handler, and the sender.
  `internets.py` and `console.py` are also left out of the coverage gate, so the
  coverage number does not show it.
- `console.py` has no test file.
- About half of the files under `modules/` have no behavioral test, or only a check
  for one past bug.
- No test talks to a real weather or chat service. Payloads in the tests are written
  from each service's documentation.
- `tests/test_dispatcher.py` tests `weather_providers/_dispatch.py`, not the bot's
  command dispatch, despite the name.

---

## Fixed

Regression tests for the December entries are in `tests/test_known_issue_fixes.py`,
`tests/test_weather_known_issues.py`, `tests/test_module_known_issues.py` and
`tests/test_cap.py`.

| # | What was wrong | Fixed |
|---|---|---|
| 1 | A provider failure in `.stock` or `.crypto` could send an API key to the channel | 2026-08-16 |
| 2 | An empty weather answer stopped the search for a better one, which could hide severe-weather alerts | 2026-12-27 |
| 3 | `.isprime` could hang the bot | 2026-08-16 |
| 4 | `.forgetme` reported a record that did not exist; the log held saved locations and links | 2026-12-27 |
| 5 | Audit records could be replaced with unkeyed ones and still verify | 2026-12-27 |
| 6 | The dependency lock did not install below Python 3.13, so CI failed | 2026-12-27 |
| 7 | The startup warning advised a file mode that disabled every secret | 2026-12-27 |
| 8 | `.tides` gave the first tides of the day, not the next ones | 2026-12-27 |
| 9 | `.uptime` in `health` and `.stats` in `mathx` were hidden by core commands of the same name; the second is now `.stat` | 2026-12-27 |
| 10 | `.health` showed `?` for two values | 2026-12-27 |
| 11 | The PurpleAir correction was applied to the wrong reading | 2026-12-27 |
| 12 | Saves could be lost to a concurrent change or a power cut | 2026-12-27 |
| 13 | `.bak` file mode, `.qr` links, provider ranking, unused metrics, `.rehash` checks, failed `.reload`, `nasa_api_key`, hour labels in the wrong time zone, and coverage gaps counted as failures | 2026-12-27 |
| 14 | A packaged install did not find its modules | 2026-12-27 |
| 15 | The bot log was readable by other users | 2026-12-27 |
| 16 | `.fingerprint` was not audited | 2026-12-27 |
| 19 | Messages lost at a reconnect, audit write failures and the worker queue were not measured; geocoding had no time limit | 2026-12-27 |
| 20 | Twitch text was sent without cleaning | 2026-12-27 |
| 21 | The sanitizer test missed modules it did not name | 2026-12-27 |
| 22 | Private command arguments, `.pwn` passwords among them, were logged | 2026-08-16, extended 2026-12-27 |
| 23 | Account names were logged next to nicks | 2026-12-27 |
| - | A capability list sent over several lines broke SASL login | 2026-12-27 |
| - | Two bots starting together over a stale lockfile could both run | 2026-12-27 |
| - | A silent client could block the metrics page | 2026-12-27 |
| - | A crafted link could make the bot open an internal address and post the page's title | 2026-12-27 |
| - | A few links to a slow server could stop logins and lookups, and keep the process from exiting | 2026-12-27 |
| - | Many login attempts at once could use several gigabytes of memory | 2026-12-27 |
| - | One `.cc` expression could freeze the bot | 2026-12-27 |
| - | An admin login stayed valid after the admin left every shared channel, for anyone with the same nick and host | 2026-12-27 |
| - | Changing nick removed an opt-out from the old name, which exposed the location saved under it | 2026-12-27 |
| - | Anyone could list the facts Claude had saved about someone else | 2026-12-27 |
| - | Link titles were skipped for the first five minutes after the machine booted | 2026-12-27 |
| - | Anyone using a nick could read, change or erase what its owner had saved under it | 2026-12-28 |
| - | Nothing checked an upgrade: a plain `git pull` took any commit, tested or not, and the documented install used unpinned packages | 2026-12-28 |
| - | CI passed when `requirements.lock` was older than a security floor in `requirements.txt` | 2026-12-28 |
| - | The only version to roll back to was `v5.0.0`, whose packages have known vulnerabilities | 2026-12-28 |
| - | Someone who could write `audit.log` could replace all of it with unkeyed records, and it verified after a restart (item 5 was only half fixed) | 2026-12-28 |
| - | A removed op kept `.skick`, `.skban` and `.ai` when the server sent the nick as `:nick` | 2026-12-28 |
| - | Any channel founder could make the bot leave another channel by naming it in their own channel's description | 2026-12-28 |
| - | A few people asking for `.help` could hold up everybody else's replies for minutes, and a full queue could drop a kick | 2026-12-28 |
| - | A long reply could be split so that someone else's text started a new line, such as `!op eve`; a split could also break an emoji | 2026-12-28 |
| - | Links to `100.64.0.0/10` were allowed. Tailscale, carriers and one cloud's metadata service use it | 2026-12-28 |
| - | `secret_store migrate` rewrote `config.ini` in place, so a full disk could destroy it | 2026-12-28 |
| - | A crash of the main task exited with code 0, so `Restart=on-failure` left the bot down | 2026-12-28 |
| - | The Claude module had no limit on paid calls: many nicks together could run up any bill | 2026-12-28 |
| - | API keys appeared in the log when a request to NASA, N2YO and similar services failed | 2026-12-28 |
| - | `.say NickServ identify ...` wrote the password to the log and the audit log | 2026-12-28 |
| - | A `users.json` over 10 MB was thrown out at the next start, with every opt-out in it | 2026-12-28 |
| - | `.forgetme` said "deleted" when the disk write had failed, and "no stored records" when the module holding them was not loaded | 2026-12-28 |
| - | An older save still in progress could bring back erased data in `seen`, `tell`, `claude` and `chatbot` (item 12 was only half fixed) | 2026-12-28 |
| - | The documented systemd unit let the bot change its own code and reach most of the system | 2026-12-28 |
| - | Nothing noticed a bot that stayed connected but had stopped working | 2026-12-28 |
| - | New scrypt password hashes used N=2^14 instead of the documented 2^17 | 2026-12-28 |
| - | A password hash removed from the config still worked after `.rehash` | 2026-12-28 |
| - | A `%` in a secret made it unreadable, and one typed into `config.ini` by hand blocked every login | 2026-12-28 |
| - | `migrate` and `delete` left `name: value` lines in place | 2026-12-28 |
| - | Failed logins from many nicks could push older records out of the audit log | 2026-12-28 |
| - | `.skban` could ban the previous holder of a nick | 2026-12-28 |
| - | A shadow-banned user could still invite the bot | 2026-12-28 |
| - | `.entropy` and `.hash` wrote the text to the log, and `.entropy` failed on long input | 2026-12-28 |
| - | The AI modules still used stored lines and settings of someone who had opted out | 2026-12-28 |
| - | A tell left in private was delivered in the channel | 2026-12-28 |
| - | With a proxy configured, a link could be checked against one address and fetched from another | 2026-12-28 |
| - | `.iss` and `.ipinfo` followed redirects received over plain HTTP | 2026-12-28 |
| - | A hostile search result page could keep a worker busy for minutes | 2026-12-28 |
| - | More than three AI calls could run at once after timeouts | 2026-12-28 |
| - | The bot kept reconnecting every 15 seconds to a server that accepted and then dropped it | 2026-12-28 |
| - | The packaging check compared the wheel with a fixed list, so a new module could be missing | 2026-12-28 |
| - | `.bak` files, the `config.ini` temp file and a new audit key followed a planted symlink | 2026-12-28 |
| - | Text inside a server line, such as a MOTD, could be read as something a user said | 2026-12-28 |
| - | `.privacy` left out what the modules store, and channels the bot had left | 2026-12-28 |
| - | Data erased with `.forgetme` stayed in the `.bak` files until the next write | 2026-12-28 |
| - | PRIVACY.md said no module sends a nick to an outside service; the AI modules do | 2026-12-28 |
| - | Saved data, rotated logs, damaged files and old audit segments were kept with no age limit | 2026-12-29 |
| - | `.health` always showed the send queue depth as `n/a` | 2026-12-29 |
| - | A handler that blocked the event loop froze the bot with nothing in the log to say which | 2026-12-29 |
| - | Counts of call sites, handlers and metrics in the docs had gone stale | 2026-12-29 |
