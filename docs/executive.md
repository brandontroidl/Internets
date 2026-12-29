# Executive summary

What the system is, how big it is, how it is built, how it is run, how it is
defended, and what is currently wrong with it. Written for someone deciding
whether to own, fund, deploy, or audit this codebase, before reading any of it.

Every count below was verified programmatically against the source on
2026-08-15, not taken from prose. Every risk in
[Current known risks](#exec-risks) was verified against the source or reproduced;
none are speculative.

## What it is

Internets is a modular IRC bot and multi-provider weather aggregator. It is one
long-lived Python process on one host, connected to one IRC network, answering
prefixed commands (default `.`) in channels and private messages. Version 6.1.0,
Python 3.10 or newer, ISC licensed.

It does three distinguishable things:

1. **A command service for IRC.** Weather, air quality, UV, pollen, alerts,
   tides, space weather, and wildfire lookups; stock, crypto, and FX quotes;
   dictionary, translation, scholarly and reference lookups; IP geolocation and
   reputation; DNS, TLS, and network calculation tools; science, security, and
   space news feeds; a calculator and unit/physics toolkit; and a set of
   entertainment commands.
2. **A weather aggregation engine.** 32 upstream providers behind one
   capability-based dispatcher with accuracy-ranked fallback, per-provider health
   tracking, circuit breakers, quota accounting, and bounded cross-provider
   gap-filling.
3. **Stateful IRC-native services.** Saved locations, seen tracking, offline
   messages, notes, reminders, channel management, and user-facing privacy
   controls (opt-out and erasure), all persisted across restarts.

There is no web UI, no database, no multi-tenancy, and no network listener except
an optional, unauthenticated Prometheus metrics exporter that is off by default.

## Scale

| Dimension | Count |
|---|---|
| Command modules | 72 loadable, 71 registering at least one command |
| Primary module commands | 174 (plus aliases) |
| Core commands | 4 public, 24 admin |
| Weather providers | 32 (20 key-gated, 12 keyless) |
| Weather capabilities | 14 dispatchable, 13 result types |
| Test files | 45 pytest files, plus a standalone `tests/run_tests.py` |
| Tests passing | 1885 passed / 9 skipped (pytest); 213 passed (`run_tests.py`) |

Notes on those numbers, because two of them are easy to misread:

- `modules/` holds 80 `.py` files. Seven register no commands: `__init__`, `base`,
  `geocode`, `units`, `_netsafe`, `_claude_intent`, and `_claude_state` are the
  module API and shared helpers. Of the 72 loadable modules, `linktitle` registers
  zero commands and runs entirely from the raw-line fanout, which is why the
  command-registering count is 71.
  `scripts/gen-command-reference.py --check` regenerates and drift-checks the
  inventory; treat it as the source of truth over any prose count.
- Coverage is measured **core-only**. `pyproject.toml` `[tool.coverage.run]`
  omits `modules/*`, `weather_providers/*`, `internets.py`, and `console.py`, so
  the 75 percent `fail_under` gate covers the core files, not the bulk of the
  code. A large minority of modules have no behavioral test file at all; the
  tests review counted 44. See [testing.md](testing.md).

## Architecture in one paragraph

A single asyncio event loop owns the IRC socket, the line parser, the IRC state
machine, command dispatch, and shutdown orchestration
(`internets.py - IRCBot`); everything user-facing is a module under `modules/`
that declares a command-to-coroutine mapping and is loaded from a file path at
runtime rather than imported as a package
(`internets.py - IRCBot.load_module()`), so command modules hot-reload while
helpers and providers do not. Blocking work - HTTP, password hashing, disk
writes - runs under `asyncio.to_thread()`, and cross-thread state is guarded by
`threading.Lock` rather than `asyncio.Lock`, which keeps the model correct under
both GIL and free-threaded builds. Outbound IRC traffic passes a priority queue
with a token-bucket rate limiter (`sender.py`); state lives in four JSON files
with checksum envelopes, atomic replace, and quarantine on a bad read
(`store.py - Store`); privileged actions append to an HMAC-chained audit log
(`audit_log.py - AuditLog`); and the weather subsystem is a separate dispatch
layer (`weather_providers/_dispatch.py - Dispatcher`) that ranks 32 providers per
capability and walks the chain until one returns data. Details:
[architecture.md](architecture.md), then [internals/](internals/index.md).

## Operational posture

- **One process, one host, one network.** No clustering. The
  `O_CREAT | O_EXCL` lockfile in `process_lock.py - ProcessLock` exists
  specifically to make a second instance impossible, because two writers would
  clobber the JSON state.
- **Runs unprivileged by design.** `internets.py - _entry()` refuses to start as
  root unless `INTERNETS_ALLOW_ROOT=1` is set, and logs the override on every
  start.
- **The deployment directory is the deployment.** Config, lock, state, audit log,
  and bot log all resolve against the working directory, so a service unit
  without `WorkingDirectory` set addresses the wrong deployment.
  See [deployment.md](deployment.md).
- **Three refresh scopes, deliberately distinct.** `.reload` for command modules,
  `.rehash`/SIGHUP for config values read at use time, `.restart` (re-exec, PID
  preserved) for everything else. Picking the wrong one succeeds quietly and
  leaves stale code running. See [operations.md](operations.md#restart-rehash-reload-which-one).
- **Observability is thin but sufficient.** A rotating log with per-subsystem
  debug control, four admin health commands (`.health`, `.stats`, `.audit`,
  `.providers`), and an optional Prometheus exporter. See
  [metrics-and-observability.md](metrics-and-observability.md).
- **Recovery is file-level.** Stop the bot, restore the directory, start it.
  Worst-case loss on a hard kill is about 30 seconds of store mutations.

## Security posture

The design is fail-closed at each boundary. In summary, with the detail behind
each pointer:

| Control | Mechanism | Detail |
|---|---|---|
| Transport | TLS 1.3 floor; downgrade to 1.2 needs `INTERNETS_ALLOW_TLS12=1` and logs a warning (`internets.py - IRCBot._connect()`) | [security-model.md](security-model.md) |
| Credential exposure | `internets.py - IRCBot._tls_or_refuse()` blocks sending any password on a plaintext link | [security-model.md](security-model.md) |
| Admin authorization | `internets.py - IRCBot.is_admin()` re-derives authority from the current hostmask on every command; an unknown or missing hostmask denies | [administration.md](administration.md) |
| Password storage | scrypt / bcrypt / argon2 with self-describing parameters; an unrecognized prefix exits at startup (`botlog.py - _validate_hash()`) | [internals/hashpw.md](internals/hashpw.md) |
| Outbound request safety | Thread-local DNS pinning re-validated per redirect hop (`modules/_netsafe.py`), closing the resolve/connect TOCTOU without breaking TLS SNI | [security-model.md](security-model.md) |
| Response handling | Every JSON fetch streams and caps the body before parse; no bare `r.json()` | [internals/modules/base.md](internals/modules/base.md) |
| Secrets | Environment variable, then `config.ini[secrets]` read only when no other user can access the file (`secret_store.py - perms_ok()`) | [configuration.md](configuration.md) |
| State integrity | Checksum envelope, atomic replace, quarantine instead of reset (`store.py - Store._read()`) | [state-and-persistence.md](state-and-persistence.md) |
| Tamper evidence | HMAC-SHA256 chained audit log with a separate 0600 key sidecar (`audit_log.py - AuditLog`) | [logging-and-auditing.md](logging-and-auditing.md) |
| Privilege | Refuses to run as root; no listener by default | [deployment.md](deployment.md) |

Accepted limitations, stated rather than defended: the metrics exporter has no
authentication of its own; the interactive console is admin-equivalent without
authentication to anyone holding the process's stdin; audit tail-truncation by
someone holding both the log and its key is undetectable without an external
append-only sink; and the log records commands with nick and host, which the
`.forgetme` erasure path cannot reach.

(exec-risks)=
## Current known risks

The defects this section used to list were fixed by 2026-12-27; the
[known-issues](known-issues.md) page records each one. What remains is limits
rather than faults:

| Risk | Impact |
|---|---|
| Erasure does not reach the application log | The log keeps nick, host and the arguments of most commands until it rotates out |
| Audit log and its key on the same host | Someone holding both, across a restart, can cut the end off undetected |
| No end-to-end dispatch test in the suite | A break between parsing and a handler would be found by users |
| Several sources are unofficial | Translation, DuckDuckGo search, Pollen.com and FML can stop working without notice |

## Invariants that should not be relaxed

Each of these has a recorded failure behind it; the reasoning is in
[design-decisions.md](design-decisions.md).

1. All IRC I/O and state mutation on one thread, blocking work off-loop, with
   `threading.Lock` around shared state.
2. `is_admin()` re-deriving authorization from the current hostmask, denying on
   an unknown or missing one.
3. DNS pinning for outbound request safety, re-validated per redirect hop -
   not an IP-literal adapter, which breaks TLS SNI.
4. `feels_like_c` and `dewpoint_c` excluded from cross-provider gap-fill,
   because a derived field imported from a provider that measured a different
   temperature produces a self-contradictory reading.
5. Quarantine, never silent reset, on an unreadable state file.
6. The HMAC key sidecar for the audit chain (see risk 5 for the part of this
   that is currently not holding).
7. `_tls_or_refuse()` as the single gate on sending any credential.
8. Streaming and capping every HTTP body before parse.
9. The process lock, released before `os.execv` because the PID survives it.

## Documentation map

| Section | Documents |
|---|---|
| Executive | this page |
| Architecture | [architecture.md](architecture.md), [irc-protocol.md](irc-protocol.md), [state-and-persistence.md](state-and-persistence.md) |
| Security | [security-model.md](security-model.md), [logging-and-auditing.md](logging-and-auditing.md), [security-policy.md](security-policy.md) |
| Operations | [deployment.md](deployment.md), [configuration.md](configuration.md), [operations.md](operations.md), [administration.md](administration.md), [troubleshooting.md](troubleshooting.md), [metrics-and-observability.md](metrics-and-observability.md), [integrations.md](integrations.md) |
| Development | [getting-started.md](getting-started.md), [command-reference.md](command-reference.md), [modules.md](modules.md), [writing-modules.md](writing-modules.md), [providers.md](providers.md), [writing-providers.md](writing-providers.md), [testing.md](testing.md), [contributing.md](contributing.md) |
| Rationale | [design-decisions.md](design-decisions.md) |
| Handoff | [handoff.md](handoff.md), [knowledge-recovery.md](knowledge-recovery.md) |
| Implementation reference | [internals/](internals/index.md), one document per source file |
| Generated API reference | `autoapi/index` |
| Project | [changelog.md](changelog.md) |

Reading order for a new owner: this page, then
[architecture.md](architecture.md), then [security-model.md](security-model.md),
then [handoff.md](handoff.md). Reading order for a new operator: this page, then
[getting-started.md](getting-started.md), then
[deployment.md](deployment.md) and [operations.md](operations.md).
