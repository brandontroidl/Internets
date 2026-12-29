"""Notices when something blocks the event loop, and names it.

Handlers must send blocking work to a thread (docs/architecture.md 2.2), and
nothing makes them.  One that forgets freezes the whole bot: no PONG, no
replies.  A task cannot report that while it lasts, so a thread watches a beat
the loop makes and, when it stops, looks at where the loop's thread is.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from pathlib import Path
from types import FrameType

log = logging.getLogger("internets.loop")

BLOCKED_S = 2.0
_BEAT_S = 0.25
_HERE = Path(__file__).resolve().parent


def where(frame: FrameType | None) -> str:
    """The innermost line of the bot's own code in *frame*'s stack.

    Only a file, line and function: no arguments, which could be private.
    """
    while frame is not None:
        path = Path(frame.f_code.co_filename)
        try:
            rel = path.resolve().relative_to(_HERE)
        except (OSError, ValueError):
            rel = None
        if rel is not None and "site-packages" not in rel.parts and path.name != Path(__file__).name:
            return f"{rel.as_posix()}:{frame.f_lineno} {frame.f_code.co_name}"
        frame = frame.f_back
    return "unknown"


class LoopWatch:
    """Counts the times the loop was blocked for ``BLOCKED_S`` or longer."""

    def __init__(self) -> None:
        self.blocked = 0          # times
        self.longest = 0.0        # seconds
        self.last_where = ""
        self._beat = 0.0
        self._loop_thread = 0
        self._stop = threading.Event()

    async def run(self) -> None:
        """Beat until cancelled.  Start it on the loop to be watched."""
        self._loop_thread = threading.get_ident()
        self._beat = time.monotonic()
        threading.Thread(target=self._watch, name="loop-watch", daemon=True).start()
        try:
            while True:
                await asyncio.sleep(_BEAT_S)
                now = time.monotonic()
                late = now - self._beat - _BEAT_S
                self._beat = now
                if late >= BLOCKED_S:
                    self.blocked += 1
                    self.longest = max(self.longest, late)
                    log.warning("event=loop_unblocked after_s=%.1f", late)
        finally:
            self._stop.set()

    def _watch(self) -> None:
        reported = 0.0
        while not self._stop.wait(_BEAT_S):
            beat = self._beat
            if beat != reported and time.monotonic() - beat >= BLOCKED_S + _BEAT_S:
                reported = beat
                self.last_where = where(sys._current_frames().get(self._loop_thread))
                log.warning("event=loop_blocked at=%s", self.last_where)
