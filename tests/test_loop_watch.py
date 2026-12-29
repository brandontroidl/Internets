"""A handler that blocks the event loop is noticed and named."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import loop_watch
from loop_watch import LoopWatch
from modules.health import HealthModule


def blocks_the_loop(seconds):
    time.sleep(seconds)


def watch(monkeypatch, work):
    monkeypatch.setattr(loop_watch, "BLOCKED_S", 0.4)
    monkeypatch.setattr(loop_watch, "_BEAT_S", 0.02)
    w = LoopWatch()

    async def go():
        t = asyncio.create_task(w.run())
        await asyncio.sleep(0.1)
        await work()
        await asyncio.sleep(0.1)
        t.cancel()
    asyncio.run(go())
    return w


def test_a_blocked_loop_is_counted_and_the_line_is_named(monkeypatch, caplog):
    async def work():
        blocks_the_loop(1.0)
    with caplog.at_level(logging.WARNING, "internets.loop"):
        w = watch(monkeypatch, work)
    assert w.blocked == 1 and w.longest >= 0.6
    assert w.last_where.startswith("tests/test_loop_watch.py:")
    assert w.last_where.endswith(" blocks_the_loop")
    assert caplog.text.count("event=loop_blocked") == 1   # once, not once per beat
    assert "event=loop_unblocked" in caplog.text


def test_work_in_a_thread_is_not_blocking(monkeypatch):
    async def work():
        await asyncio.to_thread(time.sleep, 0.9)
    w = watch(monkeypatch, work)
    assert (w.blocked, w.last_where) == (0, "")


def test_the_watching_thread_ends_with_the_task(monkeypatch):
    async def work():
        pass
    w = watch(monkeypatch, work)
    assert w._stop.is_set()


def test_the_bot_starts_it():
    src = Path(loop_watch.__file__).with_name("internets.py").read_text(encoding="utf-8")
    assert "create_task(bot._loop_watch.run()" in src


def test_health_shows_it_and_the_real_queue_depth():
    from sender import Sender

    async def go():
        said = []
        s = Sender(asyncio.get_running_loop())
        s.enqueue("PRIVMSG #a :one")
        s.enqueue("PRIVMSG #a :two")
        await asyncio.sleep(0)
        w = LoopWatch()
        w.blocked, w.longest, w.last_where = 2, 3.21, "modules/x.py:9 cmd_x"
        bot = SimpleNamespace(is_admin=lambda n: True, _sender=s, _loop_watch=w,
                              preply=lambda n, r, m: said.append(m))
        m = HealthModule(bot)
        m.on_load()
        await m.cmd_health("ann", "#a", None)
        return said
    said = asyncio.run(go())
    assert "[health] sender queue depth: 2" in said
    assert "[health] event loop: blocked 2 time(s), longest 3.2 s, last at modules/x.py:9 cmd_x" in said
