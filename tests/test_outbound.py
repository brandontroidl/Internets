"""What the bot sends: whose turn it is, and what a split reply can contain."""
from __future__ import annotations

import asyncio
import random

import pytest

from internets import IRCBot
from sender import Sender


class Wire:
    def __init__(self):
        self.lines = []

    def is_closing(self):
        return False

    def write(self, data):
        self.lines.append(data.decode().rstrip("\r\n"))

    async def drain(self):
        pass


def send_all(*messages, queue=200, settle=0.3):
    """Queue (text, priority) pairs, then send with no rate limit."""
    async def go():
        s = Sender(asyncio.get_running_loop())
        s.MAX_QUEUE = queue
        s.CAPACITY = 10_000   # no waiting, whatever the clock's resolution
        w = Wire()
        s.start(w)
        for text, pri in messages:
            s.enqueue(text, pri)
        await asyncio.sleep(settle)
        await s.stop()
        return w.lines
    return asyncio.run(go())


def test_one_reply_does_not_wait_for_ten_long_ones():
    flood = [(f"NOTICE eve{n} :line {i}", 2) for n in range(10) for i in range(15)]
    sent = send_all(*flood, ("PRIVMSG #chat :answer", 2))
    assert len(sent) == 151
    assert sent.index("PRIVMSG #chat :answer") <= 10


def test_one_targets_lines_stay_in_order():
    sent = send_all(*[(f"NOTICE {who} :{i}", 2) for i in range(20) for who in "abc"])
    for who in "abc":
        assert [s for s in sent if s.startswith(f"NOTICE {who}")] == [
            f"NOTICE {who} :{i}" for i in range(20)]


def test_a_kick_goes_before_chatter():
    sent = send_all(*[(f"PRIVMSG #a :{i}", 2) for i in range(50)], ("KICK #a eve :out", 1))
    assert sent[0] == "KICK #a eve :out"


def test_a_full_queue_drops_from_whoever_filled_it():
    flood = [(f"NOTICE eve :{i}", 2) for i in range(60)]
    sent = send_all(*flood, ("PRIVMSG #chat :answer", 2), ("KICK #a eve :out", 1),
                    ("PONG :x", 0), queue=20)
    assert len(sent) == 20
    assert {"PRIVMSG #chat :answer", "KICK #a eve :out", "PONG :x"} <= set(sent)


@pytest.fixture
def bot():
    b = IRCBot()
    b._nick = "bot"
    b.sent = []
    b.send = lambda line, priority=1: b.sent.append((line, priority))
    yield b
    b._store.stop()


def test_admins_are_answered_first_and_only_they_are(bot):
    bot._authed["boss"] = "u@h"
    bot.privmsg("Boss", "a")
    bot.notice("boss", "a")
    bot.privmsg("eve", "a")
    bot.notice("#boss", "a")
    assert [p for _, p in bot.sent] == [1, 1, 2, 2]


def test_a_flood_gets_one_notice(bot):
    bot._loop = object()
    bot.flood_limited = lambda nick: True
    for _ in range(50):
        bot._dispatch("eve", "eve", "help", None, True)
    bot._dispatch("bob", "bob", "help", None, True)
    assert [m.split()[1] for m, _ in bot.sent] == ["eve", "bob"]


def test_a_split_reply_never_starts_a_line_with_someone_elses_text(bot):
    for pad in range(380, 410):
        bot.sent.clear()
        bot.privmsg("#a", "x" * pad + "!op mallory " * 80)
        bodies = [m.split(" :", 1)[1] for m, _ in bot.sent]
        assert len(bodies) > 2
        assert all(b.startswith("\u2026 ") for b in bodies[1:])


def test_splitting_loses_nothing_and_fits(bot):
    rng = random.Random(1)
    for _ in range(300):
        text = "".join(rng.choice("ab é漢😀\x02") for _ in range(rng.randrange(1, 900)))
        chunks = bot._split_msg(text)
        assert chunks[0] + "".join(c.removeprefix("\u2026 ") for c in chunks[1:]) == text
        assert all(0 < len(c.encode()) <= bot._MAX_BODY for c in chunks)
