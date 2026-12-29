from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("internets.store")


def _utcnow() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _before(iso: str, cutoff: datetime) -> bool:
    """True if ISO timestamp ``iso`` is older than ``cutoff``.

    Parses the timestamp rather than comparing strings lexicographically,
    so a stray ``Z`` suffix, a naive value, or a different UTC offset can't
    silently mis-order the comparison.  Missing/malformed values are treated
    as stale (the previous ``"" < cutoff`` behaviour).
    """
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt < cutoff


_FLUSH_INTERVAL = 30  # seconds between periodic disk writes
_USER_MAX_AGE_DAYS = 90  # prune user entries older than this

# ── State-file schema versioning ─────────────────────────────────────
# v1 (legacy): file is the bare payload - `{"alice": "ny", ...}` etc.
# v2 (current): file is `{"schema": 2, "checksum": "<sha256>", "data": <payload>}`.
#
# On read, v2 files have their SHA-256 checksum validated.  A mismatch
# means the file is corrupt or has been tampered with - we log a
# warning and fall back to the default (empty) state rather than load
# untrusted data into memory.
#
# v1 files are accepted silently and re-written as v2 on the next flush.
_SCHEMA_VERSION = 2


def _checksum(payload: Any) -> str:
    """Return SHA-256 hex of the canonical-JSON of *payload*.

    Canonicalisation: ``sort_keys=True`` + ``separators=(',', ':')``.
    This guarantees the same data → same hash regardless of dict
    insertion order or Python version.
    """
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _wrap_v2(payload: Any) -> dict:
    """Wrap *payload* into the v2 envelope: {schema, checksum, data}."""
    return {
        "schema": _SCHEMA_VERSION,
        "checksum": _checksum(payload),
        "data": payload,
    }


class _StoreRejected(Exception):
    """A store file is present but unusable (bad schema / missing-or-wrong
    checksum / wrong shape).  Signals _read to QUARANTINE the file rather than
    silently load empty and let the next flush overwrite the only copy, which
    would lose locations, channel-rejoin state, and privacy opt-out flags."""


def _unwrap(raw: Any) -> Any:
    """Unwrap a possibly-versioned envelope and return the inner payload.

    A legacy v1 payload (no ``schema`` key) is returned unchanged so callers
    re-wrap it on the next flush.  Raises ``_StoreRejected`` if a v2 envelope
    is present but fails verification, so the caller can preserve the file for
    recovery instead of discarding it.
    """
    # v2 envelope: top-level dict with a "schema" key.
    if isinstance(raw, dict) and "schema" in raw:
        if raw.get("schema") != _SCHEMA_VERSION:
            raise _StoreRejected(f"unknown schema version {raw.get('schema')!r}")
        data = raw.get("data")
        stored_sum = raw.get("checksum")
        if not isinstance(stored_sum, str):
            raise _StoreRejected("v2 envelope missing checksum")
        if _checksum(data) != stored_sum:
            raise _StoreRejected("checksum mismatch")
        return data
    # v1 (legacy): bare payload.
    return raw


class Store:
    """
    In-memory state with periodic disk flush.

    Data is loaded once at startup and mutated in memory.  A background
    thread writes dirty datasets to disk every _FLUSH_INTERVAL seconds.
    flush() can be called manually (e.g. on shutdown) for immediate write.

    Each dataset (locations, channels, users) has its own lock so a weather
    lookup doesn't block behind a user-tracking write.
    """

    def __init__(self, loc_file: str, channels_file: str, users_file: str,
                 user_max_age_days: int = _USER_MAX_AGE_DAYS,
                 identity_file: str | None = None) -> None:
        self._lf = loc_file
        self._cf = channels_file
        self._uf = users_file
        self._if = identity_file or str(Path(users_file).with_name("identity.json"))
        # Floor at 1 day: a 0/negative age makes the prune cutoff == now, which
        # wipes ALL tracked users (and their opt-out flags) on the first flush.
        self._user_max_age = timedelta(days=max(1, user_max_age_days))

        self._loc_lock  = threading.Lock()
        self._chan_lock  = threading.Lock()
        self._user_lock = threading.Lock()
        self._id_lock   = threading.Lock()

        # Load from disk once.
        self._locs: dict[str, str]                         = self._read(loc_file, {})
        self._channels: list[str]                          = self._read(channels_file, [])
        self._users: dict[str, dict[str, dict[str, str]]]  = self._read(users_file, {})

        identity = self._read(self._if, {})
        owners = identity.get("owners")
        # nick -> {"account": services account or "", "host": user@host}
        self._owners: dict[str, dict[str, str]] = owners if isinstance(owners, dict) else {}
        opted = identity.get("opted_out")
        # Its own record, so nothing that happens to a tracking row can end it.
        self._opted: set[str] = set(opted) if isinstance(opted, list) else set()

        # Days without seeing each nick that has saved data, and the last day
        # that was counted (retention.py).
        unseen = identity.get("unseen")
        self._unseen: dict[str, int] = {
            n: d for n, d in unseen.items() if isinstance(d, int) and d >= 0
        } if isinstance(unseen, dict) else {}
        self._counted = str(identity.get("counted") or "")

        # Until 2026-12-28 an opt-out was a flag on each tracking row, plus a
        # "*" channel for people the bot had never seen.
        self._dirty_ids = self._dirty_users = False
        for ch in list(self._users):
            for nick, row in self._users[ch].items():
                if isinstance(row, dict) and row.pop("opted_out", None):
                    self._opted.add(nick)
                    self._dirty_ids = True
        if self._users.pop("*", None) is not None:
            self._dirty_users = True
        self._dirty_locs  = False
        self._dirty_chans = False

        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._flush_loop, daemon=True, name="store-flush")
        self._thread.start()

    # ── Disk I/O (private) ───────────────────────────────────────────

    _MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB cap on data files
    _MAX_USER_ROWS = 20_000            # at most about 500 bytes each
    _MAX_IDENTITIES = 40_000           # owners, and opt-outs, each

    @staticmethod
    def _read(path: str, default: Any) -> Any:
        p = Path(path)
        if not p.exists():
            return default
        try:
            size = p.stat().st_size
            if size > Store._MAX_FILE_SIZE:
                raise _StoreRejected(f"exceeds size limit ({size} bytes)")
            raw = json.loads(p.read_text(encoding="utf-8"))
            # Unwrap a v2 envelope (validates checksum) or accept a legacy v1
            # bare payload.  _unwrap raises _StoreRejected on a bad envelope.
            data = _unwrap(raw)
            # BUG-051: a corrupted file returning a list instead of a dict (or
            # vice versa) would crash on first access; reject it too.
            if type(data) is not type(default):
                raise _StoreRejected(
                    f"type {type(data).__name__}, expected {type(default).__name__}")
            return data
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, _StoreRejected) as e:
            # Do NOT silently reset to empty and let the next flush clobber the
            # only copy (which loses locations, channel-rejoin state, and
            # privacy opt-out flags).  Quarantine the suspect file so it stays
            # recoverable, then start from default.
            Store._quarantine(p, e)
            return default

    @staticmethod
    def _quarantine(p: Path, reason: object) -> None:
        """Move an unusable state file aside (keeping it for manual recovery)
        instead of letting the next flush overwrite it.  Best-effort: a
        failure here only logs."""
        try:
            if p.exists():
                dest = p.with_name(f"{p.name}.corrupt.{int(time.time())}")
                os.replace(str(p), str(dest))
                log.error("Store: %s unusable (%r) - quarantined to %s",
                          p.name, reason, dest.name)
        except OSError as e:
            log.error("Store: %s unusable (%r); quarantine failed: %r",
                      p.name, reason, e)

    @staticmethod
    def _back_up(p: Path) -> bool:
        """Copy *p* to ``<p>.bak``.  False, and a warning, if that failed."""
        if not p.exists():
            return True
        try:
            # Replaced, not written into: the old one could be a symlink, or
            # readable by others.
            fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(p.read_bytes())
                os.replace(tmp, str(p) + ".bak")
            except OSError:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as e:
            log.warning(f"Store backup {p}: {e!r}")
            return False
        return True

    def flush_erased(self) -> bool:
        """``flush()``, then replace the backups as well.

        Each backup is the file before the last write, so right after an
        erasure it is the copy that still has what was erased.
        """
        if not self.flush():
            return False
        done = True
        for lock, path in ((self._loc_lock, self._lf), (self._user_lock, self._uf),
                           (self._id_lock, self._if)):
            with lock:
                done = self._back_up(Path(path)) and done
        return done

    @staticmethod
    def _write(path: str, data: Any) -> bool:
        p = Path(path)
        tmp_path: Path | None = None
        try:
            # Wrap in a v2 envelope so future reads can verify
            # integrity.  Pretty-print for human inspection.
            text = json.dumps(_wrap_v2(data), indent=2, ensure_ascii=False)
            if len(text.encode("utf-8")) > Store._MAX_FILE_SIZE:
                # _read() would throw it out at the next start.  Keep the copy
                # that still loads.
                log.error("Store: %s not saved, it would exceed %d bytes",
                          p.name, Store._MAX_FILE_SIZE)
                return False
            fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
            tmp_path = Path(tmp)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                # Tighten perms BEFORE the atomic replace so the final
                # file is never world-readable, even momentarily.
                # locations.json holds user-supplied ZIPs, users.json
                # holds nick+hostmask+timestamps (PII).  POSIX only -
                # Windows ACLs are the operator's responsibility.
                if os.name != "nt":
                    try:
                        os.chmod(tmp_path, 0o600)
                    except OSError as e:
                        log.warning(f"Store chmod {tmp_path}: {e!r}")
                # Keep a one-deep backup of the current good file before the
                # atomic replace, so a bad write or accidental edit stays
                # recoverable.  Best-effort: a backup failure must not block
                # the write (p stays intact until os.replace).
                Store._back_up(p)
                os.replace(tmp_path, p)
                tmp_path = None  # successfully renamed - nothing to clean up
                return True
            finally:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass  # best effort - may fail on Windows if locked
        except (OSError, TypeError, ValueError) as e:
            log.warning(f"Store save {path}: {e!r}")
            return False

    # ── Flush ────────────────────────────────────────────────────────

    def _flush_loop(self) -> None:
        while not self._stop.wait(timeout=_FLUSH_INTERVAL):
            try:
                self.flush()
            except Exception:
                # A flush failure must never kill the persistence thread, which
                # would silently stop ALL future saves with no liveness signal.
                # Log and keep going; dirty datasets stay dirty and retry next
                # cycle.
                log.exception("Store flush failed; persistence thread continuing")

    def flush(self) -> bool:
        """Write any dirty datasets to disk.  Safe to call from any thread.

        Returns False if something could not be written; it is retried at the
        next flush.
        """
        with self._loc_lock:
            if self._dirty_locs and self._write(self._lf, self._locs):
                self._dirty_locs = False

        with self._chan_lock:
            if self._dirty_chans and self._write(self._cf, sorted(self._channels)):
                self._dirty_chans = False

        with self._user_lock:
            if self._dirty_users:
                self._prune_users()
                self._fit_users()
                if self._write(self._uf, self._users):
                    self._dirty_users = False

        with self._id_lock:
            if self._dirty_ids and self._write(
                    self._if, {"owners": self._owners, "opted_out": sorted(self._opted),
                               "unseen": self._unseen, "counted": self._counted}):
                self._dirty_ids = False
        return not (self._dirty_locs or self._dirty_chans
                    or self._dirty_users or self._dirty_ids)

    def stop(self) -> None:
        """Stop the flush timer and write pending data."""
        self._stop.set()
        self.flush()

    # ── User pruning ─────────────────────────────────────────────────

    def _prune_users(self) -> int:
        """Remove user entries older than _user_max_age.  Called under _user_lock.

        Returns the number of entries removed.
        """
        cutoff = datetime.now(timezone.utc) - self._user_max_age
        pruned = 0
        for ch in list(self._users):
            entries = self._users[ch]
            stale = [
                nick for nick, data in entries.items()
                if _before(data.get("last_seen", ""), cutoff)
            ]
            for nick in stale:
                del entries[nick]
                pruned += 1
            # Remove empty channel dicts.
            if not entries:
                del self._users[ch]
        if pruned:
            log.info(f"Pruned {pruned} stale user entries (>{self._user_max_age.days}d)")
        return pruned

    def _fit_users(self) -> None:
        """Drop the rows seen longest ago until the file can be read back.

        Someone cycling nicks could otherwise grow it past the size limit, and
        everything in it would be lost at the next start.  Under _user_lock.
        """
        rows = [(r.get("last_seen", ""), ch, n)
                for ch, members in self._users.items() for n, r in members.items()]
        if len(rows) <= self._MAX_USER_ROWS:
            return
        rows.sort()
        for _, ch, nick in rows[:len(rows) - self._MAX_USER_ROWS]:
            del self._users[ch][nick]
        self._users = {ch: m for ch, m in self._users.items() if m}
        log.warning("Store: dropped the %d oldest tracking rows, keeping %d",
                    len(rows) - self._MAX_USER_ROWS, self._MAX_USER_ROWS)

    def prune_users(self) -> int:
        """Public interface: prune stale user entries.  Thread-safe.

        Returns the number of entries removed.
        """
        with self._user_lock:
            return self._prune_users()

    # ── Locations ────────────────────────────────────────────────────

    def loc_get(self, nick: str) -> str | None:
        """Return the saved location string for *nick*, or None."""
        with self._loc_lock:
            return self._locs.get(nick.lower())

    def loc_set(self, nick: str, raw: str) -> None:
        """Save a location string for *nick*."""
        with self._loc_lock:
            self._locs[nick.lower()] = raw
            self._dirty_locs = True

    def loc_del(self, nick: str) -> bool:
        """Delete saved location for *nick*.  Returns False if none existed."""
        key = nick.lower()
        with self._loc_lock:
            if key not in self._locs:
                return False
            del self._locs[key]
            self._dirty_locs = True
            return True

    def loc_nicks(self) -> set[str]:
        """Nicks with a saved location.  Old opt-outs kept in the same file
        ("__optout__:nick") are not locations."""
        with self._loc_lock:
            return {n for n in self._locs if not n.startswith("__")}

    # ── Days without seeing someone (retention.py) ───────────────────

    def saw(self, nick: str) -> None:
        """*nick* is here: start their count again, if they have one."""
        with self._id_lock:
            if self._unseen.get(nick.lower()):
                self._unseen[nick.lower()] = 0
                self._dirty_ids = True

    def count_day(self, today: date, holders: set[str],
                  present: Callable[[str], bool], watching: bool = True) -> bool:
        """Add a day for each of *holders* not *present*, once per date.

        Not *watching* (the bot is in no channel) adds nothing: nobody could
        have been seen.

        Someone new starts at 0; anyone no longer a holder is dropped.  Returns
        True on a new date at most a week after the last one.
        """
        here = {n for n in holders if present(n)}
        with self._id_lock:
            new_day = self._counted != today.isoformat()
            try:
                gap = (today - date.fromisoformat(self._counted)).days
            except ValueError:
                gap = 0
            count = {n: 0 if n in here or n not in self._unseen else self._unseen[n] + (new_day and watching)
                     for n in sorted(holders)}
            if new_day or count != self._unseen:
                self._unseen, self._counted = count, today.isoformat()
                self._dirty_ids = True
            return new_day and 1 <= gap <= 7

    def unseen_for(self, limit: int, nick: str | None = None) -> list[str]:
        """Nicks (or just *nick*) not seen for *limit* days or more."""
        with self._id_lock:
            return [n for n in ([nick] if nick else self._unseen)
                    if self._unseen.get(n, 0) >= limit]

    def expire(self, nick: str, limit: int) -> bool:
        """Delete the location and owner of *nick*, unless they came back.

        Their opt-out stays.
        """
        with self._id_lock:
            if self._unseen.get(nick, 0) < limit:
                return False
            del self._unseen[nick]
            self._owners.pop(nick, None)
            self._dirty_ids = True
        self.loc_del(nick)
        return True

    # ── Who a nick's saved data belongs to ───────────────────────────

    def owns(self, nick: str, account: str | None, host: str,
             accounts_known: bool, claim: bool = False) -> bool:
        """True if this person may use the data saved under *nick*.

        The first person to use a personal command under a nick owns it: by
        services account when they are logged in, otherwise by ``user@host``.
        Whoever is logged in to the account of the same name always owns it,
        so nobody can lock the registered owner out.  *accounts_known* says
        whether the server reports accounts at all; without that an owner is
        recognised by host.
        """
        key = nick.lower()
        acct = (account or "").lower()
        with self._id_lock:
            rec = self._owners.get(key)
            if rec is None or acct == key:
                ok = True
            elif rec.get("account") and accounts_known:
                ok = acct == rec["account"]
            else:
                ok = bool(host) and host == rec.get("host")
            if ok and claim:
                new = {"account": acct or (rec or {}).get("account", ""), "host": host}
                if new != rec and (rec or len(self._owners) < self._MAX_IDENTITIES):
                    self._owners[key] = new
                    self._dirty_ids = True
            return ok

    def owner_of(self, nick: str) -> dict[str, str] | None:
        """The owner record of *nick* (``account`` and ``host``), or None."""
        with self._id_lock:
            rec = self._owners.get(nick.lower())
            return dict(rec) if rec else None

    def release(self, nick: str) -> bool:
        """Forget who owns *nick*'s data.  False if nobody did."""
        with self._id_lock:
            if self._unseen.pop(nick.lower(), None) is not None:
                self._dirty_ids = True
            if self._owners.pop(nick.lower(), None) is None:
                return False
            self._dirty_ids = True
            return True

    # ── Channels ─────────────────────────────────────────────────────

    def channels_load(self) -> list[str]:
        """Return the saved channel list."""
        with self._chan_lock:
            return list(self._channels)

    def channels_save(self, channels: set[str] | list[str]) -> None:
        """Replace the saved channel list and mark dirty."""
        with self._chan_lock:
            self._channels = sorted(channels)
            self._dirty_chans = True

    # ── User tracking ────────────────────────────────────────────────

    def user_join(self, channel: str, nick: str, hostmask: str) -> None:
        """Record a user joining or speaking in *channel*."""
        now = _utcnow()
        self.saw(nick)
        with self._user_lock:
            ch    = self._users.setdefault(channel.lower(), {})
            entry = ch.setdefault(nick.lower(), {
                "nick": nick, "hostmask": hostmask,
                "first_seen": now, "last_seen": now,
            })
            entry.update({"last_seen": now, "hostmask": hostmask, "nick": nick})
            self._dirty_users = True

    def user_part(self, channel: str, nick: str) -> None:
        """Update last-seen timestamp when a user parts *channel*."""
        self.saw(nick)
        with self._user_lock:
            entry = self._users.get(channel.lower(), {}).get(nick.lower())
            if entry is not None:
                entry["last_seen"] = _utcnow()
                self._dirty_users = True

    def user_quit(self, nick: str) -> None:
        """Update last-seen for *nick* across all channels."""
        now = _utcnow()
        key = nick.lower()
        self.saw(nick)
        with self._user_lock:
            for ch in self._users.values():
                if (entry := ch.get(key)) is not None:
                    entry["last_seen"] = now
                    self._dirty_users = True

    def user_purge(self, nick: str) -> int:
        """Hard-delete every tracked record of *nick*, and their opt-out.

        Returns the number of channel rows removed.  Used by .forgetme
        (modules/privacy.py) to honour user data-deletion requests.
        Unlike user_quit() which only stamps last_seen, this drops the
        entry entirely; it will not reappear until the user re-joins.
        """
        key = nick.lower()
        removed = 0
        self.set_opt_out(nick, False)
        with self._user_lock:
            for ch in self._users.values():
                if key in ch:
                    del ch[key]
                    removed += 1
                    self._dirty_users = True
            # Clean up any channels left empty.
            empty = [c for c, members in self._users.items() if not members]
            for c in empty:
                del self._users[c]
        return removed

    def user_rename(self, old: str, new: str, hostmask: str) -> None:
        """Re-key a user entry when they change nicks.

        An opt-out stays on the old nick as well as moving to the new one: the
        person's saved location and past activity are still under the old one.
        """
        now      = _utcnow()
        old_key  = old.lower()
        new_key  = new.lower()
        self.saw(old)
        self.saw(new)
        if self.is_opted_out(old):
            self.set_opt_out(new, True)
        with self._user_lock:
            for ch in self._users.values():
                if old_key in ch:
                    entry = ch.pop(old_key)
                    entry.update({"nick": new, "hostmask": hostmask, "last_seen": now})
                    # The new nick may have a record of its own.
                    prev = ch.get(new_key)
                    if prev is not None:
                        entry["first_seen"] = min(
                            prev.get("first_seen") or now, entry.get("first_seen") or now)
                    ch[new_key] = entry
                    self._dirty_users = True

    @property
    def files(self) -> tuple[str, ...]:
        """Every file of this store."""
        return self._lf, self._cf, self._uf, self._if

    @property
    def personal_files(self) -> tuple[str, ...]:
        """The files of this store that name people."""
        return self._lf, self._uf, self._if

    def user_rows(self, nick: str) -> dict[str, dict[str, str]]:
        """Every tracking row of *nick*, by channel, left channels included."""
        key = nick.lower()
        with self._user_lock:
            return {c: dict(m[key]) for c, m in self._users.items() if key in m}

    def channel_users(self, channel: str) -> dict[str, dict[str, str]]:
        """Return a snapshot of tracked user data for *channel*."""
        with self._user_lock:
            ch = self._users.get(channel.lower(), {})
            return {k: dict(v) for k, v in ch.items()}

    # ── Opt-outs ─────────────────────────────────────────────────────

    def set_opt_out(self, nick: str, value: bool) -> None:
        """Record or withdraw *nick*'s opt-out from user-data tracking."""
        key = nick.lower()
        with self._id_lock:
            if value == (key in self._opted):
                return
            if not value:
                self._opted.discard(key)
            elif len(self._opted) < self._MAX_IDENTITIES:
                self._opted.add(key)
            else:
                log.error("Store: too many opt-outs, one more was not recorded")
                return
            self._dirty_ids = True

    def is_opted_out(self, nick: str) -> bool:
        """Return True if *nick* has opted out of user-data tracking."""
        with self._id_lock:
            return nick.lower() in self._opted


class RateLimiter:
    """Per-nick flood + API rate limiting, plus per-channel global gate.

    Three independent windows:

    * ``flood_check(nick, is_admin)`` - per-nick, fast (default 3s).
      Admins bypass.  Catches a single user hammering the bot.
    * ``api_check(nick)`` - per-nick, slower (default 10s).  Throttles
      the expensive paths (geocoding + weather APIs).
    * ``channel_check(channel, threshold)`` - per-channel, sliding window
      across ALL users in that channel.  Catches coordinated floods
      where N different nicks each send 1 command/second.  Returns
      True when the channel has exceeded ``threshold`` commands in
      the last ``_CHANNEL_WINDOW`` seconds.

    Periodic ``_cleanup`` evicts stale entries from all three maps.
    """
    _CLEANUP_INTERVAL = 300
    _CHANNEL_WINDOW = 10        # seconds - sliding window for channel rate
    _CHANNEL_DEFAULT_BURST = 20  # commands per window before throttling

    def __init__(self, flood_cd: int, api_cd: int) -> None:
        # Floor at 1s: a zero/negative cooldown makes `now - ts < cd` never
        # true, silently disabling the limiter.  A misconfigured threshold must
        # not turn the gate off.
        self._flood_cd = max(1, flood_cd)
        self._api_cd   = max(1, api_cd)
        self._lock     = threading.Lock()
        self._flood: dict[str, float] = {}
        self._api:   dict[str, float] = {}
        # Per-channel: list of recent command timestamps within the window.
        self._channel: dict[str, list[float]] = {}
        self._last_cleanup = time.time()

    def _cleanup(self, now: float) -> None:
        if now - self._last_cleanup < self._CLEANUP_INTERVAL:
            return
        self._flood = {k: v for k, v in self._flood.items() if now - v < self._flood_cd}
        self._api   = {k: v for k, v in self._api.items()   if now - v < self._api_cd}
        # Channel: drop entries whose entire window has elapsed.
        cutoff = now - self._CHANNEL_WINDOW
        self._channel = {
            ch: [t for t in ts if t > cutoff]
            for ch, ts in self._channel.items()
            if any(t > cutoff for t in ts)
        }
        self._last_cleanup = now

    def flood_check(self, nick: str, is_admin: bool = False) -> bool:
        """Return True if *nick* is flooding.  Admins bypass."""
        if is_admin:
            return False
        now = time.time()
        k   = nick.lower()
        with self._lock:
            self._cleanup(now)
            if now - self._flood.get(k, 0) < self._flood_cd:
                return True
            self._flood[k] = now
        return False

    def api_check(self, nick: str) -> bool:
        """Return True if *nick* has hit the API cooldown."""
        now = time.time()
        k   = nick.lower()
        with self._lock:
            self._cleanup(now)
            if now - self._api.get(k, 0) < self._api_cd:
                return True
            self._api[k] = now
        return False

    def channel_check(self, channel: str, threshold: int | None = None) -> bool:
        """Return True if *channel* has exceeded the burst threshold.

        Defends against coordinated floods across distinct nicks
        (per-nick flood/api limits don't catch those - N users each
        sending 1 command/second can still saturate the bot).
        Defaults: ``_CHANNEL_DEFAULT_BURST`` commands per
        ``_CHANNEL_WINDOW`` seconds.
        """
        if not channel or not channel.startswith(("#", "&", "+", "!")):
            return False  # not a channel (PM) - only per-nick limits apply
        cap = threshold if threshold is not None else self._CHANNEL_DEFAULT_BURST
        now = time.time()
        k = channel.lower()
        with self._lock:
            self._cleanup(now)
            cutoff = now - self._CHANNEL_WINDOW
            recent = [t for t in self._channel.get(k, []) if t > cutoff]
            if len(recent) >= cap:
                # Channel is over its budget - refuse but do NOT record
                # the new attempt (so attackers can't keep the window
                # full forever by spamming once the limit is hit).
                self._channel[k] = recent
                return True
            recent.append(now)
            self._channel[k] = recent
        return False
