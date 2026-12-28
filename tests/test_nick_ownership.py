"""Saved data belongs to the person who saved it, not to whoever has the nick."""
from __future__ import annotations

import asyncio
import json

import pytest

import internets
from internets import IRCBot
from protocol import account_tag


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(internets, "MODULES_DIR", internets.MODULES_DIR.resolve())
    monkeypatch.chdir(tmp_path)
    b = IRCBot()
    b.out = []
    b.send = lambda line, priority=1: b.out.append(line)
    b._nick = "bot"
    b.flood_limited = b.rate_limited = lambda nick: False
    b._caps = {"account-tag"}
    for name in ("notes", "tell", "location", "privacy", "remind", "weather"):
        assert b.load_module(name)[0], name
    yield b
    b._store.stop()


def say(bot, nick, text, host="u@home.example", account=None, to="bot"):
    """One private message, start to finish; returns what the bot sent."""
    bot.out.clear()

    async def go():
        bot._loop = asyncio.get_running_loop()
        tag = f"@time=x;account={account} " if account else ""
        bot._process(f"{tag}:{nick}!{host} PRIVMSG {to} :{text}")
        while bot._tasks:
            await asyncio.gather(*list(bot._tasks), return_exceptions=True)
            await asyncio.sleep(0)
    asyncio.run(go())
    return " ".join(bot.out)


COMMANDS = ["notes list", "notes add x", "tell-list", "tell-cancel", "myloc", "delloc",
            "regloc 90210", "forgetme", "privacy", "optout", "optin",
            "remind-list", "remind-cancel 1"]


@pytest.mark.parametrize("command", COMMANDS)
def test_another_host_cannot_use_the_nicks_data(bot, command):
    say(bot, "erin", "notes add the door code is 4417")
    bot.loc_set("erin", "90210")
    bot._store.set_opt_out("erin", command == "optin")
    before = json.dumps(bot._modules["notes"]._notes), bot._store.is_opted_out("erin")
    out = say(bot, "erin", command, host="x@elsewhere.example")
    assert "belongs to someone else" in out
    assert "4417" not in out and "90210" not in out
    assert bot.loc_get("erin") == "90210"
    assert before == (json.dumps(bot._modules["notes"]._notes), bot._store.is_opted_out("erin"))
    assert "4417" in say(bot, "erin", "notes list")


def test_a_logged_in_owner_keeps_the_data_on_any_host(bot):
    say(bot, "erin", "notes add secret", account="erin")
    assert "secret" in say(bot, "erin", "notes list", host="u@phone.example", account="Erin")
    # The same host is not enough once the data belongs to an account.
    assert "belongs to" in say(bot, "erin", "notes list")
    assert "belongs to" in say(bot, "erin", "notes list", account="mallory")


def test_logging_in_later_ties_the_data_to_the_account(bot):
    say(bot, "erin", "notes add secret")
    say(bot, "erin", "notes list", account="erin")
    assert "belongs to" in say(bot, "erin", "notes list")


def test_nobody_can_lock_out_the_registered_owner(bot):
    say(bot, "erin", "notes list", host="x@squatter.example", account="mallory")
    assert "no notes" in say(bot, "erin", "notes list", account="erin")
    assert "belongs to" in say(bot, "erin", "notes list", host="x@squatter.example",
                               account="mallory")


def test_a_second_nick_can_belong_to_the_same_account(bot):
    say(bot, "erin_away", "notes add secret", account="erin")
    assert "secret" in say(bot, "erin_away", "notes list", host="u@phone.example", account="erin")


def test_without_account_support_the_owner_is_known_by_host(bot):
    say(bot, "erin", "notes add secret", account="erin")
    bot._caps = set()
    assert "secret" in say(bot, "erin", "notes list")
    assert "belongs to" in say(bot, "erin", "notes list", host="x@elsewhere.example")


def test_tells_wait_for_the_owner(bot):
    say(bot, "erin", "notes list")
    say(bot, "bob", "tell erin the key is under the mat")
    assert "under the mat" not in say(bot, "erin", "hi", host="x@elsewhere.example", to="#c")
    assert "under the mat" in say(bot, "erin", "hi", to="#c")


def test_an_opted_out_location_is_not_given_to_an_impostor(bot):
    say(bot, "erin", "optout")
    bot.loc_set("erin", "90210")
    weather = bot._modules["weather"]
    say(bot, "erin", "hi", host="x@elsewhere.example")
    assert weather._resolve("erin", None)[0] is None
    assert weather._resolve("erin", "-n erin")[0] is None
    say(bot, "erin", "hi")
    assert weather._resolve("erin", None)[0] == "90210"


def test_forgetme_and_release_untie_the_nick(bot):
    say(bot, "erin", "notes add a")
    say(bot, "erin", "forgetme")
    assert bot._store.owner_of("erin") is None
    say(bot, "erin", "notes add a")
    asyncio.run(bot.cmd_release("mallory", "mallory", "erin"))
    assert bot._store.owner_of("erin"), "not an admin"
    bot.is_admin = lambda nick: True
    bot._audit = lambda *a: bot.out.append(repr(a))
    asyncio.run(bot.cmd_release("boss", "boss", "erin"))
    assert bot._store.owner_of("erin") is None and "'release', 'erin'" in " ".join(bot.out)


def test_ownership_survives_a_restart(bot, tmp_path):
    say(bot, "erin", "notes add a", account="erin")
    bot._store.flush()
    again = IRCBot()
    try:
        assert again._store.owner_of("ERIN") == {"account": "erin", "host": "u@home.example"}
    finally:
        again._store.stop()


@pytest.mark.parametrize("line,account", [
    ("@account=erin :a!b@c PRIVMSG d :e", "erin"),
    ("@time=1;account=erin;+x=1 :a!b@c PRIVMSG d :e", "erin"),
    ("@+account=erin;x/account=erin :a!b@c PRIVMSG d :e", None),   # set by the client
    ("@account= :a!b@c PRIVMSG d :e", None),
    (":a!b@c PRIVMSG d :@account=erin", None),
])
def test_account_tag(line, account):
    assert account_tag(line) == account
