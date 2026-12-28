"""Running as a service: the shipped unit, read-only code, and the watchdog."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import internets

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / "deploy" / "internets.service"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="systemd is Linux only")


@pytest.fixture
def notify(tmp_path, monkeypatch):
    """A stand-in for systemd's notification socket, watching every 0.3 s."""
    monkeypatch.chdir(tmp_path)
    path = "n"   # a full path can be too long for a socket on macOS
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.bind(path)
    s.setblocking(False)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    monkeypatch.setenv("WATCHDOG_USEC", "300000")
    monkeypatch.setenv("WATCHDOG_PID", str(os.getpid()))
    yield s
    s.close()


def pings(s):
    n = 0
    while True:
        try:
            assert s.recv(100) == b"WATCHDOG=1"
            n += 1
        except BlockingIOError:
            return n


def test_the_watchdog_stops_when_every_worker_is_stuck(notify):
    async def go():
        from concurrent.futures import ThreadPoolExecutor
        loop, free = asyncio.get_running_loop(), threading.Event()
        loop.set_default_executor(ThreadPoolExecutor(2))
        t = asyncio.create_task(internets._watchdog())
        await asyncio.sleep(0.55)
        healthy = pings(notify)
        stuck = [loop.run_in_executor(None, free.wait) for _ in range(2)]
        await asyncio.sleep(0.15)
        pings(notify)
        await asyncio.sleep(0.55)
        hung = pings(notify)
        free.set()
        await asyncio.gather(*stuck)
        await asyncio.sleep(0.25)
        again = pings(notify)
        t.cancel()
        return healthy, hung, again
    healthy, hung, again = asyncio.run(go())
    assert healthy >= 3 and hung == 0 and again >= 1


@pytest.mark.parametrize("env", [
    {"WATCHDOG_USEC": None}, {"NOTIFY_SOCKET": None}, {"WATCHDOG_USEC": "0"},
    {"WATCHDOG_USEC": "x"}, {"WATCHDOG_PID": "1"}])
def test_without_a_watchdog_nothing_runs(notify, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v) if v is not None else monkeypatch.delenv(k)
    asyncio.run(asyncio.wait_for(internets._watchdog(), 2))
    assert pings(notify) == 0


def test_the_bot_runs_from_a_code_directory_it_cannot_write(tmp_path):
    """The layout of the unit: code elsewhere, everything it writes in its own folder."""
    code, state = tmp_path / "opt", tmp_path / "state"
    shutil.copytree(ROOT, code, ignore=shutil.ignore_patterns(
        ".git", "docs*", "tests", "venv*", "build", "dist", "__pycache__", "*.ini", ".*", "*.json", "*.log*"))
    state.mkdir()
    server = socket.create_server(("127.0.0.1", 0))
    cfg = (ROOT / "config.ini.example").read_text(encoding="utf-8")
    cfg = re.sub(r"(?m)^server\s*=.*", "server = 127.0.0.1", cfg, count=1)
    cfg = re.sub(r"(?m)^port\s*=.*", f"port = {server.getsockname()[1]}", cfg, count=1)
    cfg = re.sub(r"(?m)^ssl\s*=.*", "ssl = false", cfg, count=1)
    (state / "config.ini").write_text(cfg, encoding="utf-8")
    before = {p for p in code.rglob("*")}
    for p in [code, *before]:
        p.chmod(0o555 if p.is_dir() else 0o444)
    args = re.search(r"(?m)^ExecStart=\S+ (.*)$", UNIT.read_text())[1].replace("/opt/internets", str(code))
    with open(tmp_path / "out", "w") as out:
        p = subprocess.Popen([sys.executable, *args.split()], cwd=state, stdout=out, stderr=out,
                             env=dict(os.environ, INTERNETS_ALLOW_ROOT="1"))
        try:
            server.settimeout(20)
            conn, _ = server.accept()
            conn.settimeout(10)
            conn.recv(4096)
            conn.sendall(b":s 001 Internets :hi\r\n:s 376 Internets :end\r\n"
                         b":Internets!u@h JOIN #a\r\n:eve!e@h PRIVMSG #a :.notes add x\r\n")
            deadline = time.monotonic() + 20
            while not (state / "notes.json").exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            p.terminate()
            assert p.wait(30) == 0, (tmp_path / "out").read_text()[-800:]
        finally:
            p.kill()
            for q in [code, *before]:
                q.chmod(0o755 if q.is_dir() else 0o644)
    assert {q for q in code.rglob("*")} == before
    assert {"notes.json", "channels.json", "internets.log"} <= {q.name for q in state.iterdir()}


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd-analyze")
def test_the_unit_stays_hardened():
    r = subprocess.run(["systemd-analyze", "security", "--offline=true", str(UNIT)],
                       capture_output=True, text=True)
    m = re.search(r"exposure level for \S+: ([\d.]+)", r.stdout)
    if not m:
        pytest.skip("this systemd cannot check a file")
    assert float(m[1]) < 2.0
