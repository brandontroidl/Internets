"""Tests for modules/chatbot.py. The provider call is stubbed; no network."""

import asyncio
import configparser
from types import SimpleNamespace

import pytest

import modules.chatbot as chatbot
from modules import _chat_providers as providers


class Bot:
    def __init__(self, path, extra=""):
        self.cfg = configparser.ConfigParser()
        self.cfg.read_string("[bot]\ncommand_prefix = .\n[chatbot]\n"
                             f"api_key = k\nchannels = #c\nfile = {path}\n{extra}")
        self._nick = "Internets"
        self._modules = {}
        self.opted, self.sent, self.tasks = set(), [], []
        self._store = SimpleNamespace(is_opted_out=lambda n: n.lower() in self.opted)

    def create_module_task(self, module, coro, *, name=None):
        if name == "chatbot-flush":
            coro.close()
        else:
            self.tasks.append(coro)

    def privmsg(self, target, msg):
        self.sent.append((target, msg))

    def notice(self, target, msg):
        self.sent.append((target, msg))

    def rate_limited(self, nick):
        return False

    flood_limited = channel_limited = rate_limited

    def is_admin(self, nick):
        return False

    def is_chanop(self, channel, nick):
        return nick == "op"


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(chatbot, "cred", lambda cfg, *a: "k")
    calls = []

    def build(reply="hello there", extra=""):
        def fake(name, key, model, system, user):
            calls.append((name, model, system, user))
            return reply
        monkeypatch.setattr(chatbot, "complete", fake)
        bot = Bot(tmp_path / "chat.json", extra)
        mod = chatbot.ChatbotModule(bot)
        mod.on_load()
        return bot, mod, calls

    return build


def feed(bot, mod, line):
    """Deliver one line and run what it started, inside one event loop."""
    async def run():
        mod.on_raw(line)
        while bot.tasks:
            await bot.tasks.pop(0)
    asyncio.run(run())


def say(nick, text, chan="#c"):
    return f":{nick}!u@h PRIVMSG {chan} :{text}"


def test_join_is_greeted_once(make):
    bot, mod, calls = make()
    feed(bot, mod, ":alice!u@h JOIN :#c")
    feed(bot, mod, ":alice!u@h JOIN #c")
    feed(bot, mod, ":bob!u@h JOIN #c")      # inside the per-channel gap
    assert bot.sent == [("#c", "hello there")]
    assert len(calls) == 1


def test_no_greeting_for_self_opted_out_or_disabled_channel(make):
    bot, mod, calls = make()
    bot.opted.add("eve")
    for line in (":Internets!u@h JOIN #c", ":eve!u@h JOIN #c", ":al!u@h JOIN #other"):
        feed(bot, mod, line)
    assert calls == [] and bot.sent == []


def test_addressed_reply_and_claude_takes_precedence(make):
    bot, mod, calls = make()
    feed(bot, mod, say("alice", "Internets: hi"))
    assert bot.sent == [("#c", "alice: hello there")]
    bot._modules["claude"] = object()
    feed(bot, mod, say("alice", "Internets: again"))
    assert len(calls) == 1


def test_chime_needs_context_and_honours_cooldown(make):
    bot, mod, calls = make(extra="chime_chance = 1\n")
    for i in range(8):
        feed(bot, mod, say("alice", f"line {i}"))
    assert len(calls) == 1 and bot.sent == [("#c", "hello there")]


@pytest.mark.parametrize("reply", ["SKIP", "skip.", "   "])
def test_skip_says_nothing(make, reply):
    bot, mod, _ = make(reply=reply)
    feed(bot, mod, ":alice!u@h JOIN #c")
    assert bot.sent == []


def test_output_is_one_line_and_cannot_lead_with_a_command(make):
    bot, mod, _ = make(reply="!kick bob\r\nQUIT\x02")
    feed(bot, mod, ":alice!u@h JOIN #c")
    assert bot.sent == [("#c", "kick bob QUIT")]


def test_hourly_cap(make):
    bot, mod, calls = make(extra="max_calls_per_hour = 1\n")
    feed(bot, mod, say("a", "Internets: one"))
    feed(bot, mod, say("b", "Internets: two"))
    assert len(calls) == 1


def test_opted_out_lines_are_not_recorded_and_forget_erases(make):
    bot, mod, _ = make()
    bot.opted.add("eve")
    feed(bot, mod, say("eve", "private"))
    feed(bot, mod, say("alice", "public"))
    assert [n for _, n, _ in mod.state.recent("#c")] == ["alice"]
    assert mod.forget("Alice") == 1
    assert mod.state.recent("#c") == []


def test_op_switch(make):
    bot, mod, _ = make()
    asyncio.run(mod.cmd_chatbot("rando", "#c", "off"))
    assert mod._enabled("#c")
    asyncio.run(mod.cmd_chatbot("op", "#c", "off"))
    assert not mod._enabled("#c")


@pytest.mark.parametrize("name", list(providers.PROVIDERS))
def test_request_and_reply_shapes(name):
    headers, body = providers.build_request(name, "KEY", providers.PROVIDERS[name].model,
                                            "sys", "usr")
    if name == "claude":
        assert headers["x-api-key"] == "KEY" and body["system"] == "sys"
        data = {"content": [{"type": "thinking"}, {"type": "text", "text": "ok"}]}
    else:
        assert headers["Authorization"] == "Bearer KEY"
        assert body["messages"][0] == {"role": "system", "content": "sys"}
        data = {"choices": [{"message": {"content": "ok"}}]}
    assert providers.parse_reply(name, data) == "ok"
    with pytest.raises(providers.ChatError):
        providers.parse_reply(name, {"error": "x"})
