"""Who may moderate or move the bot: op tracking and the founder check."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from internets import IRCBot
from modules.channels import ChannelsModule


@pytest.fixture
def bot():
    b = IRCBot()
    b.send = lambda *a, **k: None
    b._nick = "bot"
    b._process(":s 005 bot CHANMODES=beI,k,l,imnpst PREFIX=(qaohv)~&@%+ :are supported")
    b._process(":bot!b@h JOIN #a")
    yield b
    b._store.stop()


@pytest.mark.parametrize("mode", [
    "-o eve", "-o :eve", "-o+v eve :bob", "+k-o sekrit :eve", "+k-o :sekrit eve"])
def test_a_removed_op_is_no_longer_an_op(bot, mode):
    bot._process(":s 353 bot = #a :@eve @bob bot")
    assert bot.is_chanop("#a", "eve")
    bot._process(f":srv MODE #a {mode}")
    assert not bot.is_chanop("#a", "eve") and bot.is_chanop("#a", "bob")


def test_an_op_given_as_the_last_parameter_counts(bot):
    bot._process(":srv MODE #a +o :eve")
    assert bot.is_chanop("#a", "eve") and not bot.is_chanop("#a", ":eve")


@pytest.fixture
def chans():
    async def make():
        b = SimpleNamespace(
            cfg={"bot": {"command_prefix": "."}}, active_channels={"#victim"}, sent=[],
            is_admin=lambda n: False)
        b.send = lambda line, priority=1: b.sent.append(line)
        b.privmsg = lambda to, msg: b.sent.append(msg)
        m = ChannelsModule(b)
        m.on_load()
        return m
    loop = asyncio.new_event_loop()
    m = loop.run_until_complete(make())
    yield m
    m.on_unload()
    loop.run_until_complete(asyncio.sleep(0))
    loop.close()


def ask(m, *requests):
    """mallory (services account mallory) sends each request."""
    for method, chan in requests:
        asyncio.run(getattr(m, method)("mallory", "mallory", chan))
    m.on_raw(":s 330 bot mallory mallory :is logged in as")


def services(m, *lines):
    for text in lines:
        m.on_raw(f":ChanServ!s@services NOTICE bot :{text}")


def moved(m):
    return [s.split(" :")[0] for s in m.bot.sent if s.startswith(("PART", "JOIN"))]


HEADERS = ["Information for channel {}:", "Information on \x02{}\x02:",
           "Information about channel \x02{}\x02:"]


@pytest.mark.parametrize("header", HEADERS)
def test_the_founder_can_move_the_bot(chans, header):
    ask(chans, ("cmd_part", "#victim"))
    services(chans, header.format("#victim"), "  Founder    : mallory (last seen now)")
    assert moved(chans) == ["PART #victim"]


@pytest.mark.parametrize("header", HEADERS)
def test_someone_else_is_refused(chans, header):
    ask(chans, ("cmd_part", "#victim"))
    services(chans, header.format("#victim"), "\x02Founder\x02: alice")
    assert moved(chans) == [] and "does not match" in chans.bot.sent[-1]


@pytest.mark.parametrize("header", HEADERS)
@pytest.mark.parametrize("name", ["#victim:", "#victim.", "#victim:.", "#mine"])
def test_a_crafted_channel_does_not_answer_for_another(chans, header, name):
    ask(chans, ("cmd_part", "#victim"), ("cmd_join", name))
    services(chans, header.format(name), "  Description: visit #victim now",
             "  Founder: mallory")
    assert "PART #victim" not in moved(chans)


@pytest.mark.parametrize("line", [
    "[#mine] Information for channel #victim:",      # an entry message
    "New memo from mallory about #victim",
    "Description: Information for channel #victim:",
])
def test_only_a_header_line_names_the_channel(chans, line):
    ask(chans, ("cmd_part", "#victim"))
    services(chans, line, "Founder: mallory")
    assert moved(chans) == []


@pytest.mark.parametrize("text", [
    "Channel \x02#victim\x02 isn't registered.", "#victim is not registered.",
    "Channel #victim is not registered."])
def test_an_unregistered_channel_is_reported(chans, text):
    ask(chans, ("cmd_part", "#victim"))
    services(chans, text)
    assert moved(chans) == [] and "is not registered" in chans.bot.sent[-1]
