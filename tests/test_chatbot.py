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
        def fake(name, key, model, system, user, url):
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


def test_custom_server_needs_url_and_model_but_no_key(make, monkeypatch):
    monkeypatch.setattr(chatbot, "cred", lambda cfg, *a: "")
    make()   # installs the stub; the cases below build their own config
    for extra, ok in (("", False), ("model = m\n", False),
                      ("base_url = http://h/v1\n", False),
                      ("base_url = ftp://h/v1\nmodel = m\n", False),
                      ("base_url = http://h/v1/\nmodel = m\n", True)):
        _, mod, _ = make(extra="provider = custom\n" + extra)
        assert mod.is_configured() is ok, extra
    assert mod._url == "http://h/v1/chat/completions"
    headers, _ = providers.build_request("custom", "", "m", "s", "u")
    assert headers == {}


def test_other_providers_still_need_a_key(make, monkeypatch):
    monkeypatch.setattr(chatbot, "cred", lambda cfg, *a: "")
    _, mod, _ = make(extra="provider = deepseek\n")
    assert not mod.is_configured()


@pytest.mark.parametrize("name,limit", [
    ("chatgpt", "max_completion_tokens"), ("deepseek", "max_tokens"),
    ("gemini", "max_tokens"), ("mistral", "max_tokens"), ("custom", "max_tokens")])
def test_token_limit_parameter(name, limit):
    _, body = providers.build_request(name, "K", "m", "s", "u")
    assert {k for k in body if k.startswith("max_")} == {limit}


@pytest.mark.parametrize("content", [
    "<think>secret\nplan</think>ok",
    [{"type": "thinking", "thinking": []}, {"type": "text", "text": "ok"}]])
def test_reasoning_is_not_sent_to_the_channel(content):
    data = {"choices": [{"message": {"content": content}}]}
    assert providers.parse_reply("custom", data) == "ok"
    cut_off = {"choices": [{"message": {"content": "<think>never closed"}}]}
    assert providers.parse_reply("custom", cut_off) == ""


def test_complete_posts_to_the_right_url(monkeypatch):
    seen = []

    class Resp:
        status_code = 200
        raw = SimpleNamespace(read=lambda *a, **k: b'{"choices":[{"message":{"content":"ok"}}]}')

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(providers.requests, "post",
                        lambda url, **k: seen.append(url) or Resp())
    assert providers.complete("deepseek", "K", "m", "s", "u") == "ok"
    assert providers.complete("custom", "", "m", "s", "u", "http://h/v1/chat/completions") == "ok"
    assert seen == ["https://api.deepseek.com/chat/completions",
                    "http://h/v1/chat/completions"]
