""".forgetme: what it says is what happened, and nothing comes back."""
from __future__ import annotations

import asyncio
import configparser
import json
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import modules.base as base
from modules import privacy
from modules._claude_state import ClaudeState
from modules.notes import NotesModule
from modules.privacy import PrivacyModule
from modules.remind import RemindModule
from modules.seen import SeenModule
from modules.steam import SteamModule
from modules.tell import TellModule
from store import Store

MODULES = Path(base.__file__).parent


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = SimpleNamespace(cfg=configparser.ConfigParser(), _loop=None, _nick="bot", said=[],
                        _modules={}, _mod_lock=threading.Lock(), active_channels={"#a"})
    b.cfg.read_string("[bot]\ncommand_prefix = .\n")
    b._store = Store("l.json", "c.json", "u.json")
    b.loc_get, b.loc_del = b._store.loc_get, b._store.loc_del
    b.channel_users = b._store.channel_users
    b.privmsg = lambda to, msg: b.said.append(msg)
    yield b
    b._store.stop()


class _State:
    """The Claude module's store, with a module's forget()."""

    def __init__(self, bot):
        self.state = ClaudeState(Path("claude.json"))

    def on_load(self):
        pass

    def forget(self, nick):
        return self.state.disk.erased(self.state.forget(nick), self.state.save)


def loaded(bot, name):
    cls = {"notes": NotesModule, "tell": TellModule, "seen": SeenModule, "remind": RemindModule,
           "steam": SteamModule, "claude": _State}[name]
    m = bot._modules[name] = cls(bot)
    m.on_load()
    now = int(time.time())
    if name == "notes":
        m._notes["erin"], save = [{"text": "x", "ts": now}], m._save_notes
    elif name == "tell":
        m._tells["erin"] = [{"from": "bob", "msg": "x", "ts": now, "to": "erin"}]
        save = m._save_sync
    elif name == "seen":
        m._record("erin", "JOIN", "#a", None)
        save = m._flush_sync
    elif name == "steam":
        m._ids["erin"], save = "7", m._save_ids
    elif name == "remind":
        m._reminders[1] = {"id": 1, "nick": "erin", "channel": "#a", "msg": "x",
                           "due_ts": now + 9999, "created_ts": now}
        save = m._save
    else:
        m.state.add_fact("erin", "I like tea")
        save = m.state.save
    return m, save


FILES = {"notes": "notes.json", "tell": "tells.json", "seen": "seen.json",
         "steam": "steamids.json", "claude": "claude.json", "remind": "reminders.json"}


@pytest.mark.parametrize("name", ["notes", "tell", "seen", "steam", "claude"])
def test_a_slow_save_cannot_bring_erased_data_back(bot, monkeypatch, name):
    m, save = loaded(bot, name)
    real, slow, writing = os.fsync, threading.Event(), threading.Event()

    def fsync(fd):
        if threading.current_thread() is saver and not writing.is_set():
            writing.set()
            slow.wait(5)
        real(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    saver = threading.Thread(target=save)
    eraser = threading.Thread(target=m.forget, args=("erin",))
    saver.start()
    assert writing.wait(5)
    eraser.start()
    eraser.join(0.5)      # finishes now, or waits its turn
    slow.set()
    saver.join(5)
    eraser.join(5)
    assert "erin" not in Path(FILES[name]).read_text()


def forgetme(bot):
    bot.said.clear()
    asyncio.run(PrivacyModule(bot).cmd_forgetme("erin", "erin", None))
    return " ".join(bot.said)


@pytest.mark.parametrize("name", list(FILES))
def test_a_failed_write_is_reported_and_retried(bot, monkeypatch, name):
    m, save = loaded(bot, name)
    save()
    real = os.replace

    def fail(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(base.os, "replace", fail)
    out = forgetme(bot)
    assert "not finished" in out and type(m).__name__ in out
    assert "erin" in Path(FILES[name]).read_text()
    monkeypatch.setattr(base.os, "replace", real)
    assert "not finished" not in forgetme(bot)
    assert "erin" not in Path(FILES[name]).read_text()


def test_core_files_are_written_before_the_answer(bot, monkeypatch):
    bot._store.loc_set("erin", "90210")
    bot._store.user_join("#a", "erin", "e@h")
    bot._store.flush()
    out = forgetme(bot)
    assert "saved location" in out and "not finished" not in out
    assert "erin" not in Path("l.json").read_text() + Path("u.json").read_text()
    bot._store.loc_set("erin", "90210")
    monkeypatch.setattr(bot._store, "_write", lambda *a: False)
    assert "the bot's own files" in forgetme(bot)


@pytest.mark.parametrize("name", list(FILES))
def test_a_module_that_is_not_loaded_is_named(bot, name):
    _, save = loaded(bot, name)
    save()
    bot._modules.clear()
    out = forgetme(bot)
    assert "not erased" in out and name in out and "no stored records" not in out
    Path(FILES[name]).write_text(json.dumps({"bob": "erin was here"}))
    assert "no stored records" in forgetme(bot)


def test_every_module_that_can_forget_is_known_to_forgetme():
    holders = {p.stem for p in MODULES.glob("[a-z]*.py")
               if re.search(r"^    def forget\(", p.read_text(encoding="utf-8"), re.M)}
    assert holders - {"base"} == set(privacy._FILES)
    for name, (key, default) in privacy._FILES.items():
        source = (MODULES / f"{name}.py").read_text(encoding="utf-8")
        assert f'"{key}"' in source and f'"{default}"' in source


def test_state_files_are_private(bot):
    f = base.JsonFile(Path("x.json"))
    assert f.save(lambda: {"é": 1}) and json.loads(Path("x.json").read_text()) == {"é": 1}
    if os.name != "nt":
        assert Path("x.json").stat().st_mode & 0o777 == 0o600
    assert [p for p in os.listdir(".") if p.startswith("x")] == ["x.json"]
    assert not f.save(lambda: object()) and not f.saved
    assert [p for p in os.listdir(".") if p.startswith("x")] == ["x.json"]
