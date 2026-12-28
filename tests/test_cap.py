"""CAP negotiation: IRCBot._handle_cap() fed raw server lines."""

import sys

import pytest

_SAVED_ARGV = sys.argv
sys.argv = ["internets"]
import internets  # noqa: E402
from internets import IRCBot  # noqa: E402

sys.argv = _SAVED_ARGV


@pytest.fixture
def cap(monkeypatch):
    monkeypatch.setattr(internets, "NS_PW", "pw")
    bot = object.__new__(IRCBot)
    sent = []
    bot.send = lambda line, priority=1: sent.append(line)
    bot._tls_or_refuse = lambda _what: True
    bot._nick, bot._caps, bot._cap_offered = "n", set(), set()
    bot._cap_busy, bot._sasl_in_progress = True, False

    def feed(*lines):
        sent.clear()
        for line in lines:
            assert bot._handle_cap(line)
        return list(sent)

    feed.bot = bot
    return feed


def test_single_line_list(cap):
    assert cap(":s CAP * LS :sasl=PLAIN multi-prefix junk") == ["CAP REQ :multi-prefix sasl"]
    assert cap(":s CAP n ACK :multi-prefix sasl") == ["AUTHENTICATE PLAIN"]


@pytest.mark.parametrize("first", ["multi-prefix server-time", "junk other", ""])
def test_multiline_list_waits_for_the_last_line(cap, first):
    # Nothing may go out until the list ends: CAP END here loses SASL.
    assert cap(f":s CAP * LS * :{first}") == []
    assert cap.bot._cap_busy
    req, = cap(":s CAP * LS :sasl=PLAIN away-notify")
    want = {"sasl", "away-notify"} | ({"multi-prefix", "server-time"} if "multi" in first else set())
    assert set(req.removeprefix("CAP REQ :").split()) == want
    assert cap(f":s CAP n ACK :{' '.join(want)}") == ["AUTHENTICATE PLAIN"]


def test_first_capability_of_a_continuation_line_is_kept(cap):
    assert cap(":s CAP * LS * :sasl=PLAIN", ":s CAP * LS :junk") == ["CAP REQ :sasl"]


def test_nothing_wanted_ends_negotiation_once(cap):
    assert cap(":s CAP * LS * :junk", ":s CAP * LS :other") == ["CAP END"]
    assert not cap.bot._cap_busy


def test_list_does_not_leak_into_the_next_one(cap):
    cap(":s CAP * LS :sasl")
    assert cap(":s CAP * LS :multi-prefix") == ["CAP REQ :multi-prefix"]


def test_new_capability_after_login_does_not_restart_negotiation(cap):
    cap(":s CAP * LS :multi-prefix", ":s CAP n ACK :multi-prefix")   # no sasl: ends
    assert not cap.bot._cap_busy
    assert cap(":s CAP n NEW :away-notify", ":s CAP n ACK :away-notify") == ["CAP REQ :away-notify"]
    assert cap.bot._caps == {"multi-prefix", "away-notify"}
