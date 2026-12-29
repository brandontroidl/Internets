"""Deletes stored data that has reached its age limit ([retention] in config.ini).

Saved data goes by days without the person being seen.  Those are counted, one
for each day the bot ran, rather than worked out from dates: a bot that was off
for a year has not watched anybody stay away, and a wrong system clock must not
delete everything at once.

Files go by their date, and only on a day that follows a recorded one closely,
for the same reason.
"""

from __future__ import annotations

import asyncio
import glob
import logging
import logging.handlers
import re
import time
from configparser import ConfigParser
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import audit_log

log = logging.getLogger("internets.retention")

# key -> (default, smallest value accepted), in days.  0 keeps it forever.
LIMITS = {
    "saved_data_days": (365, 30),
    "rotated_log_days": (30, 1),
    "damaged_file_days": (30, 1),
    "audit_segment_days": (365, 30),
}
_FIRST = 300      # seconds after start, so modules are loaded
_INTERVAL = 3600


def days(cfg: ConfigParser, key: str) -> int:
    """The limit *key*.  An unusable value means the default, with a warning."""
    default, low = LIMITS[key]
    raw = cfg.get("retention", key, fallback="").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        if value == 0 or low <= value <= 36500:
            return value
    except ValueError:
        pass
    log.warning("[retention] %s = %s must be 0 or at least %d, using %d", key, raw, low, default)
    return default


def saved_until(cfg: ConfigParser) -> str:
    """How long saved data is kept, for people to read."""
    n = days(cfg, "saved_data_days")
    return "kept until you delete it" + (f", or {n} days without seeing you" if n else "")


def _expire_saved(bot: Any, today: date) -> bool:
    """Count the day, then delete what belongs to people gone too long.

    Returns whether this is a new day that follows the last one closely.
    """
    store = bot._store
    with bot._mod_lock:
        mods = list(bot._modules.items())
    holders = store.loc_nicks()
    keeps = {}
    for name, mod in mods:
        try:
            keeps[name] = {n.lower() for n in mod.saved_nicks()}
        except Exception as e:  # noqa: BLE001 - one module must not stop the rest
            log.warning("retention: %s.saved_nicks failed: %s", name, type(e).__name__)
            return False   # its people would look as if they had nothing
        holders |= keeps[name]
    steady: bool = store.count_day(today, holders, bot._in_view, bool(bot._members))
    limit = days(bot.cfg, "saved_data_days")
    if not limit:
        return steady
    gone = 0
    for nick in store.unseen_for(limit):
        done = True
        for name, mod in mods:
            if nick not in keeps[name]:
                continue
            if not store.unseen_for(limit, nick):
                done = False   # they came back just now
                break
            try:
                mod.forget(nick)
            except Exception as e:  # noqa: BLE001
                log.warning("retention: %s could not save a deletion: %s",
                            name, type(e).__name__)
                done = False
        if done and store.expire(nick, limit):
            gone += 1
    if gone:
        if not store.flush_erased():
            log.warning("retention: could not save the deletion, will retry")
        log.info("retention: deleted the saved data of %d people not seen for %d days",
                 gone, limit)
    return steady


def _unlink(paths: list[Path], what: str) -> None:
    n = 0
    for p in paths:
        try:
            p.unlink()
            n += 1
        except OSError as e:
            log.warning("retention: could not delete %s: %s", p.name, type(e).__name__)
    if n:
        log.info("retention: deleted %d %s", n, what)


def _numbered(base: Path, middle: str) -> list[tuple[Path, int]]:
    """Files named ``<base><middle><digits>``, with the number."""
    head = base.name + middle
    return [(p, int(p.name[len(head):]))
            for p in base.parent.glob(glob.escape(head) + "*")
            if re.fullmatch(r"[0-9]{1,12}", p.name[len(head):]) and p.is_file()]


def _expire_files(bot: Any, now: float) -> None:
    limit = days(bot.cfg, "rotated_log_days") * 86400
    for h in list(logging.getLogger("internets").handlers) if limit else ():
        if isinstance(h, logging.handlers.RotatingFileHandler):
            h.acquire()   # not while it renames them
            try:
                old = [p for p, _ in _numbered(Path(h.baseFilename), ".")
                       if now - p.stat().st_mtime > limit]
                _unlink(old, "rotated logs")
            finally:
                h.release()

    limit = days(bot.cfg, "damaged_file_days") * 86400
    if limit:
        _unlink([p for f in state_files(bot) for p, ts in _numbered(f, ".corrupt.")
                 if now - ts > limit], "damaged files")

    keep = days(bot.cfg, "audit_segment_days")
    if keep:
        n = audit_log.default().expire_rotated(keep, now)
        if n:
            log.info("retention: deleted %d audit segments", n)


def state_files(bot: Any) -> list[Path]:
    """Every state file that can leave a damaged copy behind."""
    from modules.privacy import FILES  # noqa: PLC0415 - modules load after the core
    names = [*bot._store.files, bot.cfg.get("bot", "shadow_bans_file", fallback="")
             or "shadow_bans.json"]
    names += [bot.cfg.get(m, key, fallback="") or default for m, (key, default) in FILES.items()]
    return [Path(n) for n in names]


def sweep(bot: Any, now: float | None = None) -> None:
    """Apply every limit once.  Blocking: run it in a thread."""
    now = time.time() if now is None else now
    if _expire_saved(bot, datetime.fromtimestamp(now, timezone.utc).date()):
        _expire_files(bot, now)


async def run(bot: Any) -> None:
    """Sweep every hour until cancelled."""
    await asyncio.sleep(_FIRST)
    while True:
        try:
            await asyncio.to_thread(sweep, bot)
        except Exception as e:  # noqa: BLE001 - try again in an hour
            log.error("retention: sweep failed: %s: %s", type(e).__name__, e)
        await asyncio.sleep(_INTERVAL)
