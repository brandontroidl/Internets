"""Every kind of personal data has an owner, a purpose, a lifetime, and a way out.

docs/data-retention.md is the inventory.  These tests hold it to the code, so a
new store cannot appear without a row in every table.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

import modules.base as base
from modules import privacy
from tests.test_erasure import FILES, bot, forgetme, loaded  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parent.parent
SPEC = (ROOT / "docs" / "data-retention.md").read_text(encoding="utf-8")


def table(letter):
    """The rows of one table, by datum."""
    part = SPEC.split(f"## Table {letter}:", 1)[1].split("\n## ", 1)[0] + "\n\n"
    rows = [[c.strip() for c in line.strip("|").split("|")]
            for line in part.split("\n\n| ", 1)[1].split("\n\n", 1)[0].strip().split("\n")]
    head, body = rows[0], rows[2:]
    assert all(len(r) == len(head) and all(r) for r in body), f"incomplete row in table {letter}"
    names = [r[0] for r in body]
    assert len(names) == len(set(names)), f"duplicate datum in table {letter}"
    return {r[0]: r[1:] for r in body}


def test_every_table_covers_the_same_data():
    a = table("A")
    for letter in "BCD":
        assert set(table(letter)) == set(a), f"table {letter} differs from table A"


def test_every_file_the_bot_writes_is_in_the_inventory():
    files = " ".join(cells[1] for cells in table("A").values())
    known = [d for _, d in privacy._FILES.values()] + [
        "users.json", "identity.json", "locations.json", "channels.json", "shadow_bans.json",
        "audit.log", "internets.log", "debug_file", ".json.bak", ".corrupt."]
    assert [f for f in known if f not in files] == []


def test_a_module_that_writes_files_answers_for_them():
    """Writing anything makes a module a data holder: it must erase, disclose,
    and be known to .forgetme while it is not loaded."""
    writes = re.compile(r"JsonFile\(|mkstemp|write_text|write_bytes|open\([^)]*[\"'][wax]b?[\"']|sqlite3")
    holders = {p.stem for p in (ROOT / "modules").glob("[a-z]*.py")
               if p.stem != "base" and writes.search(
                   re.sub(r"(?m)#.*$", "", p.read_text(encoding="utf-8")))}
    # These two keep their state through _claude_state.py.
    assert holders | {"claude", "chatbot"} == set(privacy._FILES)
    for name in privacy._FILES:
        src = (ROOT / "modules" / f"{name}.py").read_text(encoding="utf-8")
        assert "    def forget(" in src and "    def held(" in src, name


def test_the_public_notice_names_every_file():
    notice = (ROOT / "PRIVACY.md").read_text(encoding="utf-8")
    kept = notice.split("## How long things are kept", 1)[1].split("\n## ", 1)[0]
    for f in [d for _, d in privacy._FILES.values()] + ["users.json", "locations.json"]:
        assert f"`{f}`" in notice.split("## What leaves", 1)[0] and f"`{f}`" in kept, f


def ask(bot, arg=None):
    bot.said.clear()
    asyncio.run(privacy.PrivacyModule(bot).cmd_privacy("erin", "erin", arg))
    return "\n".join(bot.said)


SHOWN = {"notes": "1 note", "tell": "1 message(s) waiting", "seen": "last activity",
         "steam": "Steam ID 7", "remind": "1 reminder"}


@pytest.mark.parametrize("name", list(SHOWN))
def test_privacy_shows_what_forgetme_erases(bot, name):  # noqa: F811
    loaded(bot, name)
    assert SHOWN[name] in ask(bot)
    forgetme(bot)
    assert f"{name}:" not in ask(bot)


def test_full_adds_the_contents_and_only_your_own(bot):  # noqa: F811
    m, _ = loaded(bot, "notes")
    m._notes["erin"][0]["text"] = "door code\r\nQUIT"
    m._notes["bob"] = [{"text": "bobs secret", "ts": 1}]
    t, _ = loaded(bot, "tell")
    t._tells["bob"] = [{"from": "Erin", "to": "bob", "msg": "call me", "ts": 9e9}]
    assert "door code" not in ask(bot)
    out = ask(bot, "full")
    assert "door code" in out and "call me" in out and "bobs secret" not in out
    assert all("\r" not in s and "\n" not in s for s in bot.said)
    # A waiting tell is announced, not read out before it is delivered.
    t._tells["erin"][0]["msg"] = "surprise party"
    assert "surprise" not in ask(bot, "full")


def test_ai_records_are_shown_even_while_opted_out(tmp_path):
    from modules._claude_state import ClaudeState
    s = ClaudeState(tmp_path / "c.json")
    s.add_fact("erin", "I like tea")
    s.set_pref("erin", "tz", "Europe/Paris")
    s.set_persona("#a", "a pirate", "erin")
    s.log_line("#a", "Erin", "hello")
    s.hidden = lambda n: True
    out = "\n".join(s.held("ERIN", full=True))
    for part in ("I like tea", "Europe/Paris", "a pirate", "1 in #a"):
        assert part in out
    assert s.held("bob", full=True) == []
    s.forget("erin")
    assert s.held("erin") == []


def test_privacy_shows_channels_the_bot_has_left(bot):  # noqa: F811
    bot._store.user_join("#left", "erin", "e@h")
    assert "#left" in ask(bot)


def test_one_broken_module_does_not_hide_the_others(bot):  # noqa: F811
    loaded(bot, "notes")
    m, _ = loaded(bot, "steam")
    m.held = lambda *a: 1 / 0
    out = ask(bot)
    assert "1 note" in out and "steam: could not be read" in out


def test_erased_data_is_gone_from_the_backups(bot):  # noqa: F811
    s = bot._store
    for i in range(2):   # the second write makes the backup
        s.loc_set("erin", f"9021{i}")
        s.user_join("#a", "erin", "e@h")
        s.owns("erin", "erin", f"e@h{i}", True, claim=True)
        assert s.flush()
    baks = [Path(f"{p}.bak") for p in s.personal_files]
    assert all("erin" in b.read_text() for b in baks)
    forgetme(bot)
    assert all("erin" not in b.read_text() for b in baks)


def test_a_backup_that_could_not_be_replaced_is_reported(bot, monkeypatch):  # noqa: F811
    bot._store.loc_set("erin", "90210")
    monkeypatch.setattr(type(bot._store), "_back_up", staticmethod(lambda p: False))
    assert "not finished" in forgetme(bot)


@pytest.mark.parametrize("name", ["notes.json", "u.json"])
def test_a_damaged_copy_that_names_you_is_reported(bot, name):  # noqa: F811
    Path(f"{name}.corrupt.1700000000").write_text('{"Erin": [broken')
    assert f"{name}.corrupt.1700000000" in ask(bot)
    out = forgetme(bot)
    assert "not erased" in out and f"{name}.corrupt.1700000000" in out
    assert "no stored records" not in out


def test_forgetme_says_the_logs_remain(bot):  # noqa: F811
    loaded(bot, "notes")
    assert "logs still have" in forgetme(bot)


def test_modules_that_keep_nothing_say_nothing():
    assert base.BotModule.held(object(), "erin") == []
