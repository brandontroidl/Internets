"""An admin session ends when the bot can no longer see its owner leave."""
from __future__ import annotations

import pytest

import internets
from internets import IRCBot

HM = "web@gateway.example"


@pytest.fixture
def bot(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(internets.time, "monotonic", lambda: now[0])
    b = IRCBot()
    b.send = lambda *a, **k: None
    b.wait = lambda s: now.__setitem__(0, now[0] + s)
    b._nick = "bot"

    def login():
        b._process(f":boss!{HM} PRIVMSG bot :hello")
        b._authed["boss"] = HM
        b._admin_used["boss"] = now[0]
    b.login = login
    yield b
    b._store.stop()


def join(b, chan, *names):
    b._process(f":bot!b@h JOIN {chan}")
    b._process(f":s 353 bot = {chan} :@bot {' '.join(names)}")


def test_leaving_the_last_shared_channel_ends_the_session(bot):
    join(bot, "#a", "boss")
    join(bot, "#b", "+boss")
    bot.login()
    bot._process(f":boss!{HM} PART #a :bye")
    assert bot.is_admin("boss"), "still visible in #b"
    bot._process(f":boss!{HM} PART #b")
    assert "boss" not in bot._authed
    bot._process(f":boss!{HM} PRIVMSG bot :hello")   # someone else, same host
    assert not bot.is_admin("boss")


@pytest.mark.parametrize("kick", ["KICK #a boss :out", "KICK #a boss", "KICK #a :boss"])
def test_a_kick_from_the_last_channel_ends_it(bot, kick):
    join(bot, "#a", "boss")
    bot.login()
    bot._process(f":op!o@h {kick}")
    assert not bot.is_admin("boss")


def test_a_visible_admin_never_times_out(bot):
    join(bot, "#a")
    bot._process(f":boss!{HM} JOIN #a")
    bot.login()
    bot.wait(30 * 86400)
    assert bot.is_admin("boss")


def test_an_admin_without_a_shared_channel_times_out_when_idle(bot):
    bot.login()
    for _ in range(5):                       # use keeps it alive
        bot.wait(bot._ADMIN_IDLE_S - 1)
        assert bot.is_admin("boss")
    bot.wait(bot._ADMIN_IDLE_S + 1)
    assert not bot.is_admin("boss")
    assert "boss" not in bot._authed


def test_the_bot_leaving_starts_the_idle_rule(bot):
    join(bot, "#a", "boss")
    bot.login()
    bot.wait(bot._ADMIN_IDLE_S + 1)
    bot._process(":op!o@h KICK #a bot :out")
    assert not bot.is_admin("boss")


def test_a_session_with_no_recorded_use_is_refused(bot):
    bot.login()
    del bot._admin_used["boss"]
    assert not bot.is_admin("boss")


def test_membership_follows_nick_changes_and_quits(bot):
    join(bot, "#a", "boss", "x")
    bot._process(":x!u@h NICK y")
    assert bot._in_view("y") and not bot._in_view("x")
    bot._process(":y!u@h QUIT :gone")
    assert not bot._in_view("y")


def test_idle_sessions_are_swept(bot):
    bot.login()
    bot.wait(bot._ADMIN_IDLE_S + 1)
    bot._drop_idle_admins()
    assert not bot._authed
