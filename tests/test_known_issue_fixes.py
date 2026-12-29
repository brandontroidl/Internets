"""Regressions for defects that docs/known-issues.md used to list (core and storage)."""

import asyncio
import configparser
import json
import logging
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

_SAVED_ARGV = sys.argv
sys.argv = ["internets"]
import botlog  # noqa: E402
import config  # noqa: E402
import internets  # noqa: E402

sys.argv = _SAVED_ARGV

import audit_log  # noqa: E402
import secret_store  # noqa: E402
from metrics import MetricsRegistry  # noqa: E402
from modules import base  # noqa: E402
from modules.health import HealthModule  # noqa: E402
from modules.mathx import MathxModule  # noqa: E402
from modules.notes import NotesModule  # noqa: E402
from modules.steam import SteamModule  # noqa: E402
from sender import Sender  # noqa: E402
from store import Store  # noqa: E402

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


# ── audit log ──────────────────────────────────────────────────────────

def _legacy_chain(prev, n):
    out = []
    for i in range(n):
        h = audit_log._sha_record(prev, "t", "a", "h", "x", str(i))
        out.append(json.dumps({"ts": "t", "actor": "a", "host": "h", "action": "x",
                               "args": str(i), "prev_hash": prev, "this_hash": h}))
        prev = h
    return out


def test_audit_legacy_prefix_verifies_but_a_downgraded_tail_does_not(tmp_path):
    path = tmp_path / "audit.log"
    path.write_text("\n".join(_legacy_chain(audit_log._GENESIS_HASH, 2)) + "\n")
    log = audit_log.AuditLog(path)
    log.record("a", "h", "real")
    log.seal()
    assert log.verify() == (True, -1)

    lines = path.read_text().splitlines()
    tip = json.loads(lines[-1])["this_hash"]
    path.write_text("\n".join(lines + _legacy_chain(tip, 1)) + "\n")
    assert audit_log.AuditLog(path).verify() == (False, 3)


def test_a_forged_log_fails_after_a_restart_without_the_key(tmp_path):
    path = tmp_path / "audit.log"
    audit_log.AuditLog(path).record("mallory", "h", "raw", "OPER x y")
    forged = "\n".join(_legacy_chain(audit_log._GENESIS_HASH, 2)) + "\n"
    path.write_text(forged)
    assert audit_log.AuditLog(path).verify() == (False, 0)
    # Deleting the key does not make a new one vouch for it.
    path.with_name("audit.log.key").unlink()
    assert audit_log.AuditLog(path).verify() == (False, 0)


def test_a_seal_covers_only_what_it_was_made_for(tmp_path):
    path = tmp_path / "audit.log"
    path.write_text("\n".join(_legacy_chain(audit_log._GENESIS_HASH, 2)) + "\n")
    rotated = tmp_path / "audit.log.20200101T000000Z"
    rotated.write_text("\n".join(_legacy_chain(audit_log._GENESIS_HASH, 3)) + "\n")
    log = audit_log.AuditLog(path)
    assert log.seal() == 2 and log.seal() == 0
    assert log.verify() == (True, -1) and log.verify_rotated() == [(rotated.name, True, -1)]
    path.write_text("\n".join(_legacy_chain(audit_log._GENESIS_HASH, 4)) + "\n")
    assert audit_log.AuditLog(path).verify() == (False, 0)
    path.write_text(path.read_text().replace('"actor": "a"', '"actor": "b"'))
    with pytest.raises(ValueError):
        audit_log.AuditLog(path).seal()


def test_audit_running_process_notices_truncation_and_rewrite(tmp_path):
    path = tmp_path / "audit.log"
    log = audit_log.AuditLog(path)
    log.record("a", "h", "one")
    log.record("a", "h", "two")
    first = path.read_text().splitlines()[0]
    path.write_text(first + "\n")
    assert log.verify()[0] is False
    path.write_text("\n".join(_legacy_chain(audit_log._GENESIS_HASH, 2)) + "\n")
    assert log.verify()[0] is False


def test_audit_rotated_segments_survive_and_are_verified(tmp_path, monkeypatch):
    monkeypatch.setattr(audit_log, "_MAX_BYTES", 1)
    path = tmp_path / "audit.log"
    log = audit_log.AuditLog(path)
    for i in range(4):   # three rotations inside one second
        log.record("a", "h", f"r{i}")
    segs = log.verify_rotated()
    assert len(segs) == 3 and all(ok for _, ok, _ in segs)
    victim = tmp_path / segs[0][0]
    victim.write_text(victim.read_text().replace('"actor":"a"', '"actor":"b"'))
    assert [ok for _, ok, _ in log.verify_rotated()].count(False) == 1


# ── files ──────────────────────────────────────────────────────────────

@posix
@pytest.mark.parametrize("m,ok", [(0o600, True), (0o400, True), (0o640, False), (0o604, False)])
def test_secret_file_mode(tmp_path, m, ok):
    p = tmp_path / "config.ini"
    p.write_text("x")
    p.chmod(m)
    assert secret_store.perms_ok(p)[0] is ok


@posix
def test_bot_log_is_private_including_rotated_copies(tmp_path):
    p = tmp_path / "bot.log"
    p.write_text("")
    p.chmod(0o644)
    h = botlog._PrivateRotatingFileHandler(p, maxBytes=20, backupCount=2)
    for _ in range(3):
        h.emit(logging.makeLogRecord({"msg": "x" * 30}))
    h.close()
    logs = list(tmp_path.glob("bot.log*"))
    assert len(logs) > 1 and {mode(f) for f in logs} == {0o600}


@posix
def test_store_backup_is_private(tmp_path):
    p = tmp_path / "users.json"
    Store._write(str(p), {"a": 1})
    bak = tmp_path / "users.json.bak"
    bak.write_text("")
    bak.chmod(0o644)
    Store._write(str(p), {"a": 2})
    assert mode(bak) == 0o600 and json.loads(bak.read_text())["data"] == {"a": 1}


@pytest.fixture
def store(tmp_path):
    s = Store(*(str(tmp_path / f) for f in ("l.json", "c.json", "u.json")))
    yield s
    s.stop()


def test_purge_does_not_report_or_leave_a_phantom_row(store):
    store.set_opt_out("ghost", False)
    assert store.user_purge("ghost") == 0 and store._users == {}
    store.set_opt_out("ghost", True)
    assert store.user_purge("ghost") == 0
    assert not store.is_opted_out("ghost") and store._users == {}


# ── module state files ─────────────────────────────────────────────────

def _bot(**sections):
    cfg = configparser.ConfigParser()
    cfg.read_dict({"bot": {"command_prefix": "."}, **sections})
    return SimpleNamespace(cfg=cfg, sent=[], rate_limited=lambda n: False,
                           privmsg=lambda t, m: None, notice=lambda t, m: None)


@pytest.mark.parametrize("cls,section,key", [
    (NotesModule, "notes", "file"), (SteamModule, "steam", "steamids_file")])
def test_corrupt_state_file_is_kept(tmp_path, cls, section, key):
    p = tmp_path / "state.json"
    p.write_text("{broken")
    mod = cls(_bot(**{section: {key: str(p)}}))
    mod.on_load()
    kept, = tmp_path.glob("state.json.corrupt.*")
    assert kept.read_text() == "{broken" and not p.exists()


def test_notes_added_while_saving_are_not_lost(tmp_path):
    p = tmp_path / "n.json"
    mod = NotesModule(_bot(notes={"file": str(p)}))
    mod.on_load()
    errors = []

    def saver():
        try:
            for _ in range(60):
                mod._save_notes()
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    t = threading.Thread(target=saver)
    t.start()
    for i in range(400):
        mod._do_add(f"n{i}", "#c", f"n{i}", "hello")
    t.join()
    mod._save_notes()
    assert not errors and len(json.loads(p.read_text())) == 400


def test_steam_save_survives_mkstemp_failure(tmp_path, monkeypatch):
    mod = SteamModule(_bot(steam={"steamids_file": str(tmp_path / "s.json")}))
    mod.on_load()
    monkeypatch.setattr("modules.base.tempfile.mkstemp",
                        lambda **k: (_ for _ in ()).throw(OSError("full")))
    mod._save_ids()   # used to raise UnboundLocalError


# ── loader ─────────────────────────────────────────────────────────────

_MOD = '''
from modules.base import BotModule
class M(BotModule):
    COMMANDS = {"zz": "cmd_zz"}
    VERSION = %d
    def on_load(self):
        %s
    async def cmd_zz(self, nick, reply_to, arg): pass
def setup(bot): return M(bot)
'''


@pytest.fixture
def loader(tmp_path, monkeypatch):
    monkeypatch.setattr(internets, "MODULES_DIR", tmp_path)
    bot = object.__new__(internets.IRCBot)
    bot._mod_lock = threading.Lock()
    bot._modules, bot._commands, bot._module_tasks = {}, {}, {}
    bot._modules_seen = set()
    bot.cfg = {}
    path = tmp_path / "zed.py"
    path.write_text(_MOD % (1, "pass"))
    assert bot.load_module("zed")[0]
    return bot, path


@pytest.mark.parametrize("new", ["def broken(:", "x = 1", _MOD % (2, "raise OSError('no')")])
def test_failed_reload_keeps_a_working_module(loader, new):
    bot, path = loader
    path.write_text(new)
    ok, msg = bot.reload_module("zed")
    assert not ok and "old version" in msg
    assert bot._modules["zed"].VERSION == 1 and "zz" in bot._commands


def test_good_reload_takes_the_new_version(loader):
    bot, path = loader
    path.write_text(_MOD % (2, "pass") + "# edited\n")   # new size: pyc key is mtime+size
    assert bot.reload_module("zed")[0] and bot._modules["zed"].VERSION == 2


def test_no_shipped_command_is_hidden_by_a_core_command():
    import importlib
    core = set(internets.IRCBot._CORE)
    root = Path(internets.__file__).parent / "modules"
    hidden = {}
    for p in root.glob("*.py"):
        mod = importlib.import_module(f"modules.{p.stem}")
        for v in vars(mod).values():
            if isinstance(v, type) and issubclass(v, base.BotModule) and v.__module__ == mod.__name__:
                if core & set(v.COMMANDS):
                    hidden[p.stem] = core & set(v.COMMANDS)
    assert hidden == {}
    assert "stat" in MathxModule.COMMANDS and "uptime" not in HealthModule.COMMANDS


# ── the rest ───────────────────────────────────────────────────────────

def test_rehash_refuses_an_empty_prefix_and_keeps_the_config(tmp_path, monkeypatch):
    before = dict(config.cfg["bot"])
    p = tmp_path / "config.ini"
    p.write_text("[bot]\ncommand_prefix =\napi_cooldown = 5\n")
    monkeypatch.setattr(config, "CONFIG_PATH", str(p))
    with pytest.raises(ValueError):
        config.reload_config()
    assert dict(config.cfg["bot"]) == before


@pytest.mark.parametrize("ip", ["fec0::1", "::ffff:10.0.0.1", "127.0.0.1"])
def test_resolve_public_matches_the_other_ssrf_guard(monkeypatch, ip):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 0))])
    with pytest.raises(ValueError):
        base.resolve_public("host.example")


def test_reconnect_counts_discarded_messages():
    async def run():
        drops = []
        s = Sender(asyncio.get_running_loop(), on_drop=lambda: drops.append(1))
        for i in range(3):
            s._safe_put((1, i, "x"))
        await s.stop()
        return len(drops)
    assert asyncio.run(run()) == 3


def test_metrics_collector_runs_per_render_and_cannot_break_it():
    reg = MetricsRegistry()
    reg.add_collector(lambda: reg.sender_queue_depth.set(7))
    reg.add_collector(lambda: 1 / 0)
    assert "internets_sender_queue_depth 7" in reg.render()


def test_live_gauges():
    from loop_watch import LoopWatch
    from metrics import registry
    bot = object.__new__(internets.IRCBot)
    bot._modules, bot._modules_seen = {"dice": object()}, {"dice", "gone"}
    bot._authed, bot._sender = {"al": "h"}, None
    bot._loop_watch = LoopWatch()
    bot._loop_watch.blocked = 3
    bot._collect_metrics()
    text = registry.render()
    assert 'internets_module_loaded{module="dice"} 1' in text
    assert 'internets_module_loaded{module="gone"} 0' in text
    assert "internets_authed_admins_count 1" in text
    assert "internets_loop_blocked 3" in text


def test_private_text_commands_are_not_logged():
    from modules.location import LocationModule
    from modules.remind import RemindModule
    from modules.tell import TellModule
    for cls, cmd in ((NotesModule, "notes"), (TellModule, "tell"),
                     (RemindModule, "remind"), (LocationModule, "regloc")):
        assert cmd in cls.SECRET_ARGS


# ── module output ──────────────────────────────────────────────────────

def test_own_bold_survives_and_upstream_control_bytes_do_not():
    assert base.strip_line(f"{base.BOLD}hi{base.BOLD} \x02\x03x") == "\x02hi\x02 x"


def test_no_module_sanitizes_away_its_own_bold():
    import re
    root = Path(internets.__file__).parent / "modules"
    bad = [p.name for p in root.glob("*.py") if p.name != "base.py"
           and re.search(r'strip_ctrl\(\s*f?"[^"]*\\x02', p.read_text(encoding="utf-8"))]
    assert bad == []


def test_twitch_strips_formatting_from_upstream_text():
    from modules.twitch import _dispatch_sync
    api = SimpleNamespace(get_channel_info=lambda a: {
        "broadcaster_name": "a\x03\x34", "title": "t\x02\x07x", "game_name": "g\x1f"})
    out = _dispatch_sync(api, "c", "chan")
    assert "\x03" not in out and "\x07" not in out and "\x1f" not in out


def test_qr_link_is_whole_or_refused():
    from modules.qr import QRModule
    bot = _bot()
    bot.privmsg = lambda t, m: bot.sent.append(m)
    mod = QRModule(bot)
    asyncio.run(mod.cmd_qr("al", "#c", "hello world"))
    asyncio.run(mod.cmd_qr("al", "#c", "é" * 200))
    assert bot.sent[0].endswith("data=hello%20world") and "too long" in bot.sent[1]


# ── process lock, protocol, startup ──────────────────────────────────

def test_stale_lock_race_has_one_winner(tmp_path, monkeypatch):
    """B judged the old file stale, but A has already replaced it."""
    import socket
    from process_lock import LockHeld, ProcessLock
    p = tmp_path / "x.pid"
    p.write_text(f"999999999|1.0|{socket.gethostname()}\n")
    a, b = ProcessLock(p), ProcessLock(p)
    real = b._remove_stale

    def late(judged):
        a.acquire()
        real(judged)
    monkeypatch.setattr(b, "_remove_stale", late)
    with pytest.raises(LockHeld):
        b.acquire()
    assert p.read_text().startswith(f"{os.getpid()}|")
    a.release()
    assert list(tmp_path.iterdir()) == []


def test_a_lock_still_being_written_is_not_removed(tmp_path):
    from process_lock import LockHeld, ProcessLock
    p = tmp_path / "x.pid"
    p.touch()
    with pytest.raises(LockHeld):
        ProcessLock(p).acquire()
    os.utime(p, (1, 1))
    lock = ProcessLock(p)
    lock.acquire()
    lock.release()


def test_names_uses_the_servers_own_prefix_symbols():
    from protocol import parse_names_entry
    assert parse_names_entry("!boss", {"!": "a", "@": "o", "+": "v"}) == ("boss", True)
    assert parse_names_entry("&x", {"&": "v", "@": "o"}) == ("x", False)
    assert parse_names_entry("@x", {}) == ("@x", False)


def test_help_text_cannot_add_lines():
    from metrics import MetricsRegistry
    r = MetricsRegistry()
    r.counter("t_total", "a\nb\\c")
    assert "# HELP t_total a\\nb\\\\c\n" in r.render()


def test_loglevel_clears_subsystem_debug():
    import botlog
    f = botlog.log_filter
    before = f.base_level
    try:
        botlog.apply_debug(["weather"], lambda *_: None)
        botlog.apply_loglevel(["WARNING"], lambda *_: None)
        assert not f.active_subsystems()
    finally:
        f.set_base_level(before)
