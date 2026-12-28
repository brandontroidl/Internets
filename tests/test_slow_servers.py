"""A slow server must not hold a worker thread, a login, or the process."""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

import modules._netsafe as ns
from modules import linktitle


@pytest.fixture
def drip(monkeypatch):
    """Factory: a server that sends *head*, then one byte every 0.2 s."""
    for k in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(ns, "ip_is_blocked", lambda ip: False)
    stop, socks = threading.Event(), []

    def serve(conn, head):
        try:
            conn.recv(65536)
            conn.sendall(head)
            while not stop.wait(0.2):
                conn.sendall(b"x")
        except OSError:
            pass

    def make(head: bytes) -> str:
        srv = socket.create_server(("127.0.0.1", 0))
        socks.append(srv)

        def accept():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                socks.append(c)
                threading.Thread(target=serve, args=(c, head), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        return f"http://127.0.0.1:{srv.getsockname()[1]}/"
    yield make
    stop.set()
    for s in socks:
        s.close()


BODY = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 700000\r\n\r\n"


@pytest.mark.parametrize("head", [BODY, BODY.replace(b"Content-Length: 700000\r\n", b""),
                                  b"HTTP/1.1 200 OK\r\nX-Slow: "],
                         ids=["body", "body-no-length", "headers"])
def test_total_time_is_bounded(drip, head):
    url = drip(head)
    t = time.monotonic()
    try:
        with ns.safe_open("GET", url, "ua", timeout=5, total=1) as r:
            r.raw.read(700000, decode_content=True)
    except ns.requests.RequestException:
        pass   # the only error type callers handle
    assert 0.8 < time.monotonic() - t < 3


def test_redirects_share_one_deadline(drip):
    slow = drip(b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\nX-Slow: ")
    t = time.monotonic()
    with pytest.raises(ns.requests.RequestException):
        with ns.safe_open("GET", slow, "ua", timeout=5, total=1):
            pass
    assert time.monotonic() - t < 3


def test_link_titles_use_few_threads_and_drop_the_rest(drip, monkeypatch):
    base = drip(BODY)
    monkeypatch.setattr(ns, "DEFAULT_TOTAL", 1)
    monkeypatch.setattr(linktitle, "_IGNORE_HOSTS", frozenset())

    async def run():
        said = []
        mod = linktitle.LinkTitleModule(SimpleNamespace(
            cfg={"bot": {}}, _nick="bot", privmsg=lambda *a: said.append(a)))
        monkeypatch.setattr("modules.base.cred", lambda *a, **k: "ua")
        mod.on_load()
        before = threading.active_count()
        for i in range(30):
            mod.on_raw(f":u!u@h PRIVMSG #c{i} :{base}{i}")
        await asyncio.sleep(0.4)
        busy = mod._fetching
        # The shared pool is untouched while titles are being fetched.
        await asyncio.wait_for(asyncio.to_thread(int), 0.5)
        await asyncio.sleep(1.5)
        after = mod._fetching
        mod.on_unload()
        return before, busy, after
    _, busy, after = asyncio.run(run())
    assert busy == linktitle._MAX_FETCHES == 4
    assert after == 0


@pytest.mark.parametrize("uptime", [0.5, 60.0, 1e6])
def test_first_link_is_announced_however_recently_the_machine_booted(monkeypatch, uptime):
    """monotonic() counts from boot, so "never seen" must not read as "seen at 0"."""
    mod = linktitle.LinkTitleModule(SimpleNamespace(cfg={"bot": {}}, _nick="bot"))
    monkeypatch.setattr("modules.base.cred", lambda *a, **k: "ua")
    mod.on_load()
    monkeypatch.setattr(linktitle, "time", SimpleNamespace(monotonic=lambda: uptime))
    url = "https://example.com/a"
    assert not mod._should_skip("#c", url)
    mod._mark("#c", url)
    assert mod._should_skip("#c", url)
    mod.on_unload()


def test_login_works_while_the_worker_pool_is_full(monkeypatch):
    """Password checks have their own threads."""
    monkeypatch.setattr("sys.argv", ["internets"])   # importing the bot reads it
    import admin_cmds
    release = threading.Event()

    async def run():
        import concurrent.futures as cf
        loop = asyncio.get_running_loop()
        pool = cf.ThreadPoolExecutor(1)
        loop.set_default_executor(pool)
        stuck = loop.run_in_executor(None, release.wait)
        said = []
        monkeypatch.setattr(admin_cmds, "get_hash", lambda: "scrypt$x")
        monkeypatch.setattr(admin_cmds, "verify_password", lambda p, h: p == "right")
        me = SimpleNamespace(
            _auth_lock=threading.RLock(), _auth_fails={}, _authed={}, _admin_used={}, _nick="bot",
            _nick_hosts={"boss": "u@h"}, _AUTH_CLEANUP_THRESHOLD=9, _AUTH_LOCKOUT=300,
            _AUTH_MAX_FAILS=5, preply=lambda n, r, m: said.append(m), _audit=lambda *a: None)
        try:
            await asyncio.wait_for(
                admin_cmds.AdminCommandsMixin.cmd_auth(me, "boss", "boss", "right"), 3)
        finally:
            release.set()
            await stuck
        return said, me._authed
    said, authed = asyncio.run(run())
    assert authed == {"boss": "u@h"}, said


@pytest.mark.parametrize("crash", [False, True])
def test_process_exits_with_a_stuck_worker(tmp_path, crash):
    """Shutdown may not wait for a thread that never returns."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = textwrap.dedent("""
        import asyncio, sys, time
        sys.argv = ["internets.py", "--no-console"]
        import internets
        async def run(self):
            import concurrent.futures as cf
            loop = asyncio.get_running_loop()
            self._executor = cf.ThreadPoolExecutor(2)
            loop.set_default_executor(self._executor)
            loop.run_in_executor(None, time.sleep, 60)
            await asyncio.sleep(0.2)
            self._store.loc_set("erin", "90210")
            if CRASH:
                raise RuntimeError("boom")
        internets.IRCBot.run = run
        internets._entry()
    """).replace("CRASH", str(crash))
    env = dict(os.environ, PYTHONPATH=root, INTERNETS_ALLOW_ROOT="1")
    with open(os.path.join(root, "config.ini.example"), encoding="utf-8") as f:
        (tmp_path / "config.ini").write_text(f.read(), encoding="utf-8")
    t = time.monotonic()
    p = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env,
                       timeout=40, capture_output=True, text=True)
    assert time.monotonic() - t < 25, p.stderr[-500:]
    # A supervisor restarts the bot only if a crash looks like one.
    assert p.returncode == (1 if crash else 0), p.stderr[-500:]
    assert (tmp_path / "locations.json").exists() is crash   # the stub run() saves nothing
    assert not (tmp_path / "internets.pid").exists()


def test_a_crash_exits_1_without_stuck_workers(tmp_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = textwrap.dedent("""
        import sys
        sys.argv = ["internets.py", "--no-console"]
        import internets
        async def run(self):
            raise RuntimeError("boom")
        internets.IRCBot.run = run
        internets._entry()
    """)
    with open(os.path.join(root, "config.ini.example"), encoding="utf-8") as f:
        (tmp_path / "config.ini").write_text(f.read(), encoding="utf-8")
    p = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, timeout=40,
                       env=dict(os.environ, PYTHONPATH=root, INTERNETS_ALLOW_ROOT="1"),
                       capture_output=True, text=True)
    assert p.returncode == 1 and "bot_crashed" in p.stdout + p.stderr
    assert not (tmp_path / "internets.pid").exists()
