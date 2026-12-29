from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from retention import saved_until
from .base import BotModule, NotSaved, help_row, strip_ctrl

log = logging.getLogger("internets.privacy")

# Legacy opt-out key prefix.  Earlier versions of this module squatted
# on a reserved key inside ``locations.json`` (``__optout__:<nick>``)
# because ``store.Store`` lacked an opt-out column.  The column now
# exists (``store.set_opt_out``/``store.is_opted_out``) and that is the
# source of truth.  We keep the legacy prefix only to migrate it forward
# on next access; never write to it.
_LEGACY_OPTOUT_KEY_PREFIX = "__optout__:"


# Modules that keep records by nick: [section] key and default of their file.
# A module that is not loaded cannot erase its file, so .forgetme looks there.
FILES: dict[str, tuple[str, str]] = {
    "seen": ("file", "seen.json"), "tell": ("file", "tells.json"),
    "notes": ("file", "notes.json"), "remind": ("file", "reminders.json"),
    "steam": ("steamids_file", "steamids.json"),
    "claude": ("file", "claude.json"), "chatbot": ("file", "chatbot.json"),
}


def _legacy_optout_key(nick: str) -> str:
    return f"{_LEGACY_OPTOUT_KEY_PREFIX}{nick.lower()}"


class PrivacyModule(BotModule):
    """User-facing data-protection commands.

    Implements the minimum surface needed for a GDPR-style hygiene pass:

    * ``.forgetme`` - right to erasure: purges the invoking nick from every
      dataset the bot owns (saved location + per-channel tracking entries).
    * ``.privacy`` - transparency: privately lists everything the bot has
      stored about the invoking nick, including their own hostmask.
    * ``.optout`` / ``.optin`` - toggle a per-nick opt-out flag stored as
      a real column on every user-tracking record (``store.set_opt_out``).
      Cross-user lookups in ``modules/weather.py`` (``-n <nick>``) honour
      the flag; ``modules/location.py``'s self-only commands intentionally
      do not.  Any legacy flag stored under the old ``__optout__:`` key
      scheme is migrated forward on first access.

    ``.forgetme`` and ``.privacy`` are PM-only via ``_require_pm``: leaking a
    saved location or hostmask into a public channel would itself be a privacy
    regression.  ``.optout`` and ``.optin`` are usable in channel because they
    disclose nothing about the user; both answer by NOTICE to the invoker.
    """

    COMMANDS: dict[str, str] = {
        "forgetme": "cmd_forgetme",
        "privacy":  "cmd_privacy",
        "optout":   "cmd_optout",
        "optin":    "cmd_optin",
    }
    PERSONAL = frozenset(COMMANDS)

    # ── Helpers ──────────────────────────────────────────────────────

    def _is_pm(self, nick: str, reply_to: str) -> bool:
        """True when *reply_to* is the invoking nick (i.e. a PM)."""
        return not reply_to.startswith(("#", "&", "+", "!"))

    def _require_pm(self, nick: str, reply_to: str, cmd: str) -> bool:
        """Reject channel use of a PM-only command.  Returns True if OK."""
        if self._is_pm(nick, reply_to):
            return True
        p = self.bot.cfg["bot"]["command_prefix"]
        self.bot.notice(
            nick,
            f"{nick}: {p}{cmd} is PM-only - please /msg me directly so "
            "your data isn't echoed into the channel.",
        )
        return False

    def _store_is_opted_out(self, nick: str) -> bool:
        """Read the canonical opt-out flag from ``store.Store``."""
        store = getattr(self.bot, "_store", None)
        fn = getattr(store, "is_opted_out", None)
        return bool(fn(nick)) if callable(fn) else False

    def _store_set_opt_out(self, nick: str, value: bool) -> bool:
        """Write the canonical opt-out flag; returns True iff the store accepted it."""
        store = getattr(self.bot, "_store", None)
        fn = getattr(store, "set_opt_out", None)
        if not callable(fn):
            return False
        fn(nick, bool(value))
        return True

    def _is_opted_out(self, nick: str) -> bool:
        """Return True if *nick* is opted out.

        Reads the canonical store column first, then falls back to the
        legacy ``__optout__:<nick>`` key.  If the legacy flag exists but
        the canonical column does not, migrate the value forward and
        clean up the legacy entry - so the answer becomes stable on next
        access.
        """
        if self._store_is_opted_out(nick):
            return True
        legacy_set = self.bot.loc_get(_legacy_optout_key(nick)) is not None
        if legacy_set:
            # One-shot migration: move legacy → canonical, drop legacy.
            if self._store_set_opt_out(nick, True):
                self.bot.loc_del(_legacy_optout_key(nick))
                log.info(f"opt-out migrated {nick} (legacy → store)")
                return True
            # Canonical store unavailable for some reason - honour legacy.
            return True
        return False

    def _own_hostmask(self, nick: str) -> str | None:
        """Best-effort lookup of the invoker's own current hostmask.

        Reads the bot's in-memory ``_nick_hosts`` cache, which is updated
        on every PRIVMSG from the user.  Returns None if we somehow
        haven't observed it yet.  We deliberately never look up another
        user's hostmask through this helper.
        """
        return getattr(self.bot, "_nick_hosts", {}).get(nick.lower())

    def _left_in_files(self, nick: str) -> tuple[list[str], list[str]]:
        """Where *nick* is named out of reach of ``forget()``: modules that are
        not loaded, and damaged files that were set aside."""
        loaded = getattr(self.bot, "_modules", {})
        needles = {json.dumps(nick.lower()), json.dumps(nick.lower(), ensure_ascii=False)}

        def names_them(path: Path) -> bool:
            try:
                text = path.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                return True   # cannot tell, so say so
            return any(n in text for n in needles)

        missing, damaged = [], []
        paths = [Path(p) for p in self.bot._store.personal_files]
        for name, (key, default) in FILES.items():
            path = Path(self.bot.cfg.get(name, key, fallback="") or default)
            paths.append(path)
            if name not in loaded and path.exists() and names_them(path):
                missing.append(name)
        for path in paths:
            damaged += [p.name for p in sorted(path.parent.glob(f"{path.name}.corrupt.*"))
                        if names_them(p)]
        return missing, damaged

    # ── Commands ─────────────────────────────────────────────────────

    async def cmd_forgetme(self, nick: str, reply_to: str, arg: str | None) -> None:
        """Purge every record of the invoking nick from bot-owned storage.

        Currently deletes:
          * the saved location (``loc_del``)
          * the opt-out flag itself (so a future ``.optin`` is honest)
        Hard-deletes (via ``store.user_purge``):
          * per-channel user-tracking entries - erased immediately, no
            wait for the 90-day prune cycle.
        """
        if not self._require_pm(nick, reply_to, "forgetme"):
            return

        deleted: list[str] = []

        # 1. Saved location, if any.
        if self.bot.loc_del(nick):
            deleted.append("saved location")

        # 2. Opt-out flag - clear both the canonical column and any
        #    legacy key so the opt-in/opt-out cycle stays truthful after
        #    a purge.  Not surfaced in the user confirmation: it's
        #    bookkeeping, not user data per se.
        #    user_purge() below removes the canonical flag with the rows.
        self.bot.loc_del(_legacy_optout_key(nick))

        # 3. Channel-tracking entries.  We snapshot the channels we care
        #    about *before* mutating, so we can tell the user exactly
        #    which channels held an entry for them.
        touched_chans: list[str] = []
        try:
            for ch in self.bot.active_channels:
                ch_users = self.bot.channel_users(ch)
                if nick.lower() in ch_users:
                    touched_chans.append(ch)
        except Exception as e:  # noqa: BLE001 - never let privacy explode
            log.warning(f"forgetme: snapshot failed for {nick!r}: {e!r}")

        # Hard-delete: store.user_purge erases the rows immediately
        # across every channel the nick appears in.
        purged_rows = 0
        try:
            purged_rows = self.bot._store.user_purge(nick)  # type: ignore[attr-defined]
        except AttributeError:
            # user_purge is the ONLY correct erasure path.  Do NOT fall back to
            # user_quit: it RECORDS a quit (refreshes last_seen), the opposite
            # of right-to-erasure.  Fail loud and report nothing erased.
            log.error("forgetme: store.user_purge unavailable - tracking NOT erased for %r", nick)

        if purged_rows:
            deleted.append(f"tracking in {purged_rows} channel(s) (erased now)")
        elif touched_chans:
            # Snapshot saw entries but purge reported zero - race / mis-key.
            deleted.append(
                f"tracking in {len(touched_chans)} channel(s) "
                f"(scheduled for removal on next prune cycle)"
            )

        self.bot._store.release(nick)

        # Right-to-erasure must cover EVERY module that persists user PII,
        # not just location + user-tracking.  Call the BotModule.forget()
        # hook on each loaded module - seen / tell / notes / remind
        # override it; the rest no-op.  One module raising must not abort
        # erasure of the others.
        try:
            with self.bot._mod_lock:  # type: ignore[attr-defined]
                mods = list(self.bot._modules.values())  # type: ignore[attr-defined]
        except AttributeError:
            mods = []
        unsaved: list[str] = []
        for mod in mods:
            try:
                count = mod.forget(nick)
            except NotSaved as e:
                count = e.count
                unsaved.append(type(mod).__name__)
            except Exception as e:  # noqa: BLE001 - one module must not abort the rest
                log.warning(f"forgetme: {type(mod).__name__}.forget failed: {e!r}")
                unsaved.append(type(mod).__name__)
                continue
            if count:
                deleted.append(f"{count} record(s) in {type(mod).__name__}")

        # The core files are otherwise written up to 30 s later: do it now, so
        # that "deleted" is true when it is said.
        if not await asyncio.to_thread(self.bot._store.flush_erased):
            unsaved.append("the bot's own files")
        elsewhere, damaged = await asyncio.to_thread(self._left_in_files, nick)
        if unsaved:
            self.bot.privmsg(
                nick,
                f"{nick}: \x02not finished\x02 - could not be written to disk: "
                f"{', '.join(unsaved)}. Try again later, or tell an admin.")
        if elsewhere:
            self.bot.privmsg(
                nick,
                f"{nick}: \x02not erased\x02 - these modules are not loaded and may have "
                f"records of you: {', '.join(elsewhere)}. Ask an admin to load them, then "
                "run this again.")
        if damaged:
            self.bot.privmsg(
                nick,
                f"{nick}: \x02not erased\x02 - damaged files that were set aside name you: "
                f"{', '.join(damaged)}. Ask the bot's operator to delete them.")
        if unsaved or elsewhere or damaged:
            log.warning("forgetme: incomplete (unsaved=%s not_loaded=%s damaged=%s)",
                        unsaved, elsewhere, damaged)
        if not deleted and (unsaved or elsewhere or damaged):
            return

        if not deleted:
            self.bot.privmsg(
                nick,
                f"{nick}: I had no stored records for you. Nothing to delete.",
            )
            log.info(f"forgetme {nick}: no-op (no records)")
            return

        self.bot.privmsg(
            nick,
            f"{nick}: deleted - {'; '.join(deleted)}. "
            "The bot's logs still have the commands you ran. They are not erased by this: "
            "ask the bot's operator.",
        )
        log.info(f"forgetme {nick}: removed {deleted}")

    async def cmd_privacy(self, nick: str, reply_to: str, arg: str | None) -> None:
        """Privately show what the bot stores about you.  Usage: .privacy [full]"""
        if not self._require_pm(nick, reply_to, "privacy"):
            return
        full = (arg or "").strip().lower() == "full"

        # Location (if any).
        loc = self.bot.loc_get(nick)
        if loc:
            self.bot.privmsg(nick, f"{nick}: saved location: {loc!r}, {saved_until(self.bot.cfg)}")
        else:
            self.bot.privmsg(nick, f"{nick}: saved location: (none)")

        # Own hostmask - only ever the invoker's own, never anybody else's.
        hm = self._own_hostmask(nick)
        if hm:
            self.bot.privmsg(nick, f"{nick}: your current hostmask (as I see it): {hm}")

        # Every stored row, also for channels the bot has left.
        rows = self.bot._store.user_rows(nick)
        if rows:
            self.bot.privmsg(nick, f"{nick}: tracked in {len(rows)} channel(s): nick, hostmask, "
                                   "first and last seen; removed after a period without activity")
            for ch, e in sorted(rows.items()):
                self.bot.privmsg(nick, f"  {ch}: first_seen={e.get('first_seen', '?')} "
                                       f"last_seen={e.get('last_seen', '?')}"
                                       + (f" hostmask={e.get('hostmask', '?')}" if full else ""))
        else:
            self.bot.privmsg(nick, f"{nick}: not currently tracked in any channel.")

        # What each module keeps.
        with self.bot._mod_lock:
            mods = sorted(self.bot._modules.items())
        kinds = 0
        for name, mod in mods:
            try:
                lines = mod.held(nick, full)
            except Exception as e:  # noqa: BLE001 - one module must not hide the rest
                log.warning(f"privacy: {name}.held failed: {type(e).__name__}")
                lines = ["could not be read, ask an admin"]
            for line in lines:
                kinds += 1
                self.bot.privmsg(nick, strip_ctrl(line if line.startswith("  ")
                                                  else f"{nick}: {name}: {line}", 400))
        missing, damaged = await asyncio.to_thread(self._left_in_files, nick)
        if missing:
            self.bot.privmsg(nick, f"{nick}: these modules are not loaded and have records that "
                                   f"name you: {', '.join(missing)}")
        if damaged:
            self.bot.privmsg(nick, f"{nick}: damaged files that were set aside name you: "
                                   f"{', '.join(damaged)}")

        owner = self.bot._store.owner_of(nick)
        if owner:
            by = (f"services account {owner['account']}" if owner["account"]
                  else f"host {owner['host']}")
            self.bot.privmsg(nick, f"{nick}: the data under this nick is tied to your {by}")

        # Opt-out status.
        status = "opted-out" if self._is_opted_out(nick) else "opted-in (default)"
        self.bot.privmsg(nick, f"{nick}: privacy preference: {status}")

        # Pointer to docs.
        p = self.bot.cfg["bot"]["command_prefix"]
        self.bot.privmsg(
            nick,
            f"{nick}: not listed here: the bot's logs, which record commands with your nick and "
            f"host, and moderation records. "
            + ("" if full else f"For the contents, run {p}privacy full. ")
            + f"To erase, run {p}forgetme. Full policy: PRIVACY.md in the bot's source repo.",
        )
        log.info(f"privacy {nick}: disclosed (loc={'y' if loc else 'n'}, "
                 f"channels={len(rows)}, module_lines={kinds})")

    async def cmd_optout(self, nick: str, reply_to: str, arg: str | None) -> None:
        """Record a per-nick opt-out flag in the canonical store column.

        Cross-user lookups (e.g. ``.w -n <you>``) refuse once the flag is
        set; the user's own commands (``.regloc``, ``.myloc``, ``.w``
        without ``-n``) continue to work because they act on first-party
        data only.
        """
        if self._is_opted_out(nick):
            self.bot.notice(nick, f"{nick}: already opted out.")
            return
        if not self._store_set_opt_out(nick, True):
            self.bot.notice(nick, f"{nick}: opt-out is unavailable - see admin.")
            log.warning(f"optout {nick}: store unavailable")
            return
        # Belt-and-braces: drop any stale legacy key.
        self.bot.loc_del(_legacy_optout_key(nick))
        self.bot.notice(
            nick,
            f"{nick}: opted out. Other users can no longer look up your "
            f"saved location.  Run .forgetme to also erase existing records.",
        )
        log.info(f"optout {nick}")

    async def cmd_optin(self, nick: str, reply_to: str, arg: str | None) -> None:
        """Clear a previously recorded opt-out flag for the invoking nick."""
        if not self._is_opted_out(nick):
            self.bot.notice(nick, f"{nick}: you weren't opted out.")
            return
        self._store_set_opt_out(nick, False)
        self.bot.loc_del(_legacy_optout_key(nick))
        self.bot.notice(nick, f"{nick}: opted back in.")
        log.info(f"optin {nick}")

    # ── Help / configuration ─────────────────────────────────────────

    def help_lines(self, prefix: str) -> list[str]:
        return [
            help_row(prefix, "forgetme", "Erase all data the bot holds about you (PM-only)"),
            help_row(prefix, "privacy", "Show what the bot stores about you (PM-only)"),
            help_row(prefix, "optout", "Mark yourself opted-out of future tracking"),
            help_row(prefix, "optin", f"Undo a previous {prefix}optout"),
        ]

    def is_configured(self) -> bool:
        """Privacy commands need no API key - always available."""
        return True


def setup(bot: object) -> PrivacyModule:
    """Module entry point - returns a PrivacyModule instance."""
    return PrivacyModule(bot)  # type: ignore[arg-type]
