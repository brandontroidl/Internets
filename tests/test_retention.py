"""Age limits: what is old goes, and nothing else does."""
from __future__ import annotations

import asyncio
import configparser
import json
import logging
import logging.handlers
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import audit_log
import retention
from modules._claude_state import ClaudeState
from store import Store
from tests.test_erasure import bot as _bot  # noqa: F401 - fixture
from tests.test_erasure import loaded

DAY = 86400
T0 = datetime(2027, 1, 1, 12, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def bot(_bot):  # noqa: F811
    _bot.here = set()
    _bot._in_view = lambda n: n in _bot.here
    _bot._members = {"#a": {"someone"}}
    return _bot


@pytest.fixture
def audit(tmp_path, monkeypatch):
    a = audit_log.AuditLog(tmp_path / "audit.log")
    monkeypatch.setattr(audit_log, "_default_instance", a)
    return a


def run(bot, first, last):
    for d in range(first, last + 1):
        retention.sweep(bot, T0 + d * DAY)


def limits(bot, **kw):
    bot.cfg.read_dict({"retention": {k: str(v) for k, v in kw.items()}})


def test_saved_data_goes_after_a_year_unseen_and_not_a_day_sooner(bot, audit):
    m, _ = loaded(bot, "notes")
    st, _ = loaded(bot, "steam")
    bot._store.loc_set("erin", "90210")
    bot._store.owns("erin", "erin", "e@h", True, claim=True)
    bot._store.set_opt_out("erin", True)
    run(bot, 0, 364)
    assert bot.loc_get("erin") and m.saved_nicks() == {"erin"} == st.saved_nicks()
    run(bot, 365, 365)
    assert bot.loc_get("erin") is None and not m.saved_nicks() and not st.saved_nicks()
    assert bot._store.owner_of("erin") is None
    assert bot._store.is_opted_out("erin")
    for f in ("notes.json", "steamids.json", "l.json", "l.json.bak"):
        assert "erin" not in Path(f).read_text(), f


@pytest.mark.parametrize("sign", ["speaks", "parts", "quits", "renames", "pm", "present"])
def test_being_seen_starts_the_count_again(bot, audit, sign):
    bot._store.loc_set("erin", "90210")
    run(bot, 0, 300)
    s = bot._store
    {"speaks": lambda: s.user_join("#a", "Erin", "e@h"), "parts": lambda: s.user_part("#a", "Erin"),
     "quits": lambda: s.user_quit("Erin"), "renames": lambda: s.user_rename("Erin", "x", "e@h"),
     "pm": lambda: s.saw("Erin"), "present": lambda: bot.here.add("erin")}[sign]()
    run(bot, 301, 301)
    bot.here.clear()
    run(bot, 302, 660)
    assert bot.loc_get("erin") == "90210"


def test_a_private_message_counts_as_being_seen(monkeypatch):
    import internets
    seen = []
    b = object.__new__(internets.IRCBot)
    b.__dict__.update(_stats_msg_in=0, _auth_lock=threading.Lock(), _nick_hosts={},
                      _nick="bot", active_channels=set(), _mod_lock=threading.Lock(),
                      _commands={}, _store=SimpleNamespace(saw=seen.append))
    monkeypatch.setattr(internets.IRCBot, "_cmd_prefix", lambda s: ".")
    b._handle_privmsg(":erin!e@h PRIVMSG bot :hello")
    assert seen == ["erin"]


def test_time_the_bot_was_off_or_out_of_every_channel_does_not_count(bot, audit):
    bot._store.loc_set("erin", "90210")
    run(bot, 0, 10)
    run(bot, 5000, 5000)              # off for years, or a wrong clock
    assert bot._store._unseen["erin"] == 11
    bot._members = {}
    run(bot, 5001, 5400)
    assert bot._store._unseen["erin"] == 11 and bot.loc_get("erin")


def test_the_count_survives_a_restart_and_counts_a_day_once(bot, audit):
    bot._store.loc_set("erin", "90210")
    run(bot, 0, 5)
    retention.sweep(bot, T0 + 5 * DAY + 3600)
    bot._store.flush()
    assert json.loads(Path("identity.json").read_text())["data"]["unseen"] == {"erin": 5}
    again = Store("l.json", "c.json", "u.json")
    try:
        assert again._unseen == {"erin": 5}
        assert not again.count_day((datetime(2027, 1, 6)).date(), {"erin"}, lambda n: False)
        assert again._unseen == {"erin": 5}
    finally:
        again.stop()


def test_a_person_who_returns_during_the_sweep_keeps_their_data(bot, audit):
    m, _ = loaded(bot, "notes")
    run(bot, 0, 364)
    real = bot._store.unseen_for

    def back(limit, nick=None):
        out = real(limit, nick)
        if nick is None:
            bot._store.saw("erin")
        return out
    bot._store.unseen_for = back
    run(bot, 365, 365)
    assert m.saved_nicks() == {"erin"}


def test_waiting_tells_reminders_and_old_opt_outs_are_not_saved_data(bot, audit):
    for name in ("tell", "remind", "seen"):
        assert loaded(bot, name)[0].saved_nicks() == set()
    bot._store.loc_set("__optout__:erin", "1")
    assert bot._store.loc_nicks() == set()


def test_ai_data_counts_but_channel_lines_and_channel_personas_do_not(tmp_path):
    s = ClaudeState(tmp_path / "c.json")
    s.add_fact("Ann", "I like tea")
    s.set_pref("Bob", "tz", "UTC")
    s.set_persona("#a", "pirate", "Cat")
    s.set_persona("#a", "robot")
    s.log_line("#a", "Dan", "hello")
    assert s.saved_nicks() == {"ann", "bob", "cat"}


def test_a_module_that_cannot_answer_stops_the_count(bot, audit):
    m, _ = loaded(bot, "notes")
    run(bot, 0, 9)
    m.saved_nicks = lambda: 1 / 0
    run(bot, 10, 10)
    assert bot._store._unseen["erin"] == 9


def test_zero_keeps_everything(bot, audit, tmp_path):
    limits(bot, saved_data_days=0, damaged_file_days=0, rotated_log_days=0, audit_segment_days=0)
    bot._store.loc_set("erin", "90210")
    (tmp_path / "l.json.corrupt.1").write_text("x")
    run(bot, 0, 800)
    assert bot.loc_get("erin") and (tmp_path / "l.json.corrupt.1").exists()


@pytest.mark.parametrize("raw,want", [("", 365), ("400", 400), ("0", 0), ("30", 30), ("29", 365),
                                      ("-1", 365), ("soon", 365), ("99999", 365)])
def test_an_unusable_limit_means_the_default(raw, want):
    cfg = configparser.ConfigParser()
    cfg.read_dict({"retention": {"saved_data_days": raw}})
    assert retention.days(cfg, "saved_data_days") == want
    assert retention.days(configparser.ConfigParser(), "saved_data_days") == 365


def test_the_shipped_config_says_what_the_code_does():
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(Path(retention.__file__).with_name("config.ini.example"), encoding="utf-8")
    assert {k: int(v) for k, v in cfg["retention"].items()} == {
        k: d for k, (d, _) in retention.LIMITS.items()}


def test_damaged_files_go_after_30_days(bot, audit, tmp_path):
    names = ["l.json", "c.json", "u.json", "identity.json", "shadow_bans.json", "notes.json"]
    now = int(T0 + DAY)
    for n in names:
        (tmp_path / f"{n}.corrupt.{now - 31 * DAY}").write_text("old")
        (tmp_path / f"{n}.corrupt.{now - 29 * DAY}").write_text("new")
    others = ["other.json.corrupt.1", "l.json.corrupt.notes", "l.json.corrupt.1.keep"]
    for n in others:
        (tmp_path / n).write_text("mine")
    run(bot, 0, 0)     # the first day never deletes files
    assert len(list(tmp_path.glob("*.corrupt.*"))) == 2 * len(names) + 3
    run(bot, 1, 1)
    left = {p.name for p in tmp_path.glob("*.corrupt.*")}
    assert left == {f"{n}.corrupt.{now - 29 * DAY}" for n in names} | set(others)


def test_rotated_logs_go_after_30_days_and_the_live_log_stays(bot, audit, tmp_path):
    h = logging.handlers.RotatingFileHandler(tmp_path / "bot.log", maxBytes=99, backupCount=3,
                                             delay=True)
    log = logging.getLogger("internets")
    log.addHandler(h)
    try:
        for name, age in (("bot.log", 90), ("bot.log.1", 29), ("bot.log.2", 31), ("bot.log.9", 60),
                          ("bot.log.old", 90)):
            (tmp_path / name).write_text("x")
            os.utime(tmp_path / name, (T0 + DAY - age * DAY,) * 2)
        h.maxBytes = 0
        run(bot, 0, 1)
    finally:
        log.removeHandler(h)
        h.close()
    assert {p.name for p in tmp_path.glob("bot.log*")} == {"bot.log", "bot.log.1", "bot.log.old"}


def test_a_jump_in_the_clock_deletes_no_files(bot, audit, tmp_path):
    (tmp_path / f"l.json.corrupt.{int(T0)}").write_text("x")
    run(bot, 0, 1)
    run(bot, 4000, 4000)
    assert list(tmp_path.glob("l.json.corrupt.*"))


def test_old_audit_segments_go_and_the_deletion_is_recorded(bot, audit, tmp_path):
    def segment(age, broken=False):
        audit.record("ann", "a@h", "load", "x")
        when = datetime.fromtimestamp(T0 + DAY, timezone.utc) - timedelta(days=age)
        dest = tmp_path / f"audit.log.{when:%Y%m%dT%H%M%SZ}"
        audit.path.rename(dest)
        audit._tip = None
        if broken:
            dest.write_text(dest.read_text().replace("ann", "bob"))
        return dest
    old, tampered, recent = segment(366), segment(400, True), segment(364)
    audit.record("ann", "a@h", "load", "live")
    run(bot, 0, 1)
    assert not old.exists() and tampered.exists() and recent.exists()
    last = json.loads(audit.path.read_text().splitlines()[-1])
    assert last["action"] == "audit_expire" and last["args"]["deleted"] == [old.name]
    assert audit.verify() == (True, -1)


def test_a_deletion_that_cannot_be_recorded_does_not_happen(audit, tmp_path, monkeypatch):
    audit.record("ann", "a@h", "load", "x")
    seg = tmp_path / "audit.log.20200101T000000Z"
    audit.path.rename(seg)
    monkeypatch.setattr(audit, "record", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        audit.expire_rotated(365, T0)
    assert seg.exists()


def test_privacy_states_the_limit(bot):
    assert "365 days without seeing you" in "".join(loaded(bot, "notes")[0].held("erin"))
    limits(bot, saved_data_days=0)
    assert "without seeing" not in "".join(bot._modules["notes"].held("erin"))


def test_forgetme_also_removes_the_count(bot, audit):
    from tests.test_erasure import forgetme
    bot._store.loc_set("erin", "90210")
    run(bot, 0, 3)
    forgetme(bot)
    assert "erin" not in Path("identity.json").read_text()


def test_the_task_keeps_going_after_a_failure(monkeypatch):
    calls = []

    def sweep(bot):
        calls.append(bot)
        raise RuntimeError("disk")
    monkeypatch.setattr(retention, "sweep", sweep)
    monkeypatch.setattr(retention, "_FIRST", 0)
    monkeypatch.setattr(retention, "_INTERVAL", 0)

    async def go():
        t = asyncio.create_task(retention.run("bot"))
        while len(calls) < 3:
            await asyncio.sleep(0.01)
        t.cancel()
    asyncio.run(asyncio.wait_for(go(), 5))


def test_the_bot_starts_it():
    src = Path(retention.__file__).with_name("internets.py").read_text(encoding="utf-8")
    assert "create_task(retention.run(bot)" in src and "ageing.cancel()" in src
