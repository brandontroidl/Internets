"""Smaller protections, one group each.  See docs/known-issues.md."""
from __future__ import annotations

import asyncio
import configparser
import datetime
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import audit_log
import hashpw
import modules._netsafe as ns
import modules.base as base
import secret_store
from internets import IRCBot
from modules import encode, ipinfo, iss, search
from modules._claude_state import ClaudeState
from modules.tell import TellModule
from store import Store

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = IRCBot()
    b._nick, b.out = "bot", []
    b.send = lambda line, priority=1: b.out.append(line)
    yield b
    b._store.stop()


# ── password hashes ────────────────────────────────────────────────────

def test_scrypt_uses_the_documented_strength_and_old_hashes_still_work():
    h = hashpw.hash_scrypt("correct horse")
    assert h.startswith("scrypt$131072$8$1$")
    assert hashpw.verify_password("correct horse", h) and not hashpw.verify_password("x", h)
    import base64
    import hashlib
    old = hashlib.scrypt(b"pw", salt=b"s" * 32, n=16384, r=8, p=1, dklen=64)
    old = "scrypt$16384$8$1$" + base64.b64encode(b"s" * 32).decode() + "$" + base64.b64encode(old).decode()
    assert hashpw.verify_password("pw", old)


def test_a_hash_cannot_ask_for_unbounded_memory():
    assert not hashpw.verify_password("x", "scrypt$1073741824$8$1$YQ==$YQ==")


# ── configuration ──────────────────────────────────────────────────────

def _config(tmp_path, code):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    p = subprocess.run([sys.executable, "-c", "import sys; sys.argv = ['x']\nimport config, botlog, secret_store\n"
                        "from pathlib import Path\nini = Path('config.ini')\n" + code],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr[-800:]
    return p.stdout.strip().split("\n")[-1]


@pytest.fixture
def ini(tmp_path):
    p = tmp_path / "config.ini"
    p.write_text((ROOT / "config.ini.example").read_text(encoding="utf-8"), encoding="utf-8")
    p.chmod(0o600)
    return tmp_path


@pytest.mark.parametrize("local", [False, True])
def test_a_removed_password_hash_stops_working(ini, local):
    f = "config.local.ini" if local else "config.ini"
    out = _config(ini, f"""
ini.write_text('\\n'.join(l for l in ini.read_text(encoding='utf-8').split('\\n')
                         if not l.startswith('password_hash')), encoding='utf-8')
f = Path('{f}'); base = f.read_text(encoding='utf-8') if f.exists() else ''
f.write_text(base + '\\n' if not base else base.replace('[admin]', '[admin]\\npassword_hash = scrypt$x', 1), encoding='utf-8')
if not base: f.write_text('[admin]\\npassword_hash = scrypt$x\\n[extra]\\na = 1\\n')
same = config.cfg
a = botlog.get_hash()
f.write_text(base, encoding='utf-8')
b = botlog.get_hash()
print(repr((a, b, same is config.cfg, config.cfg.has_section('extra'), config.cfg['irc']['server'] != '')))
""")
    assert out == "('scrypt$x', '', True, False, True)"


def test_an_unreadable_config_changes_nothing_on_rehash(ini):
    assert _config(ini, """
ini.unlink()
try: config.reload_config(); print('accepted')
except ValueError: print('kept', config.cfg['bot']['command_prefix'])
""") == "kept ."


def test_a_percent_sign_in_a_secret(ini):
    assert _config(ini, r"""
got = []
for v in ('50%off', '%', '100%%', '%(x)s', 'a%b%c'):
    secret_store.set_value('omdb_key', v)
    got.append(secret_store.get('omdb_key') == v)
import re
text = re.sub(r'(?m)^lastfm_key *=.*', 'lastfm_key = 50%off', ini.read_text(encoding='utf-8').replace('[lastfm]', '[x]'))
ini.write_text(text, encoding='utf-8')          # typed in by hand
got += [secret_store.get('lastfm_key') == '50%off', secret_store.list_stored()['lastfm_key'] == 'file']
botlog.get_hash()                               # used to raise, so nobody could log in
print(all(got), got)
""").startswith("True")


def test_colon_lines_are_understood(tmp_path, monkeypatch):
    p = tmp_path / "config.ini"
    p.write_text("[apod]\napi_key: FROMAPOD\n[secrets]\n  omdb_key: OLD=1\nlastfm_key: GONE\n")
    p.chmod(0o600)
    monkeypatch.setattr(secret_store, "SECRETS_FILE", p)
    assert secret_store.set_value("omdb_key", "NEW") and secret_store.delete("lastfm_key") == ["file"]
    assert secret_store.migrate(p)["nasa_api_key"] == "stored:file"
    text = p.read_text()
    assert "OLD" not in text and "GONE" not in text and text.count("FROMAPOD") == 1
    assert secret_store.get("omdb_key") == "NEW" and secret_store.get("nasa_api_key") == "FROMAPOD"


# ── files ──────────────────────────────────────────────────────────────

@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_writes_do_not_follow_a_planted_symlink(tmp_path, monkeypatch):
    victim = tmp_path / "victim"
    victim.write_text("precious")
    data = str(tmp_path / "l.json")
    assert Store._write(data, {"a": "1"})
    (tmp_path / "l.json.bak").symlink_to(victim)
    assert Store._write(data, {"a": "2"})
    assert "1" in (tmp_path / "l.json.bak").read_text()
    assert (tmp_path / "l.json.bak").stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(secret_store, "SECRETS_FILE", tmp_path / "config.ini")
    (tmp_path / "config.ini.tmp").symlink_to(victim)
    secret_store.set_value("omdb_key", "x")
    (tmp_path / "audit.log.key").symlink_to(tmp_path / "elsewhere")   # points nowhere yet
    audit_log.AuditLog(tmp_path / "audit.log").record("a", "h", "x")
    assert victim.read_text() == "precious" and not (tmp_path / "elsewhere").exists()
    assert not [p for p in tmp_path.glob("*.tmp") if not p.is_symlink()]


# ── who said what ──────────────────────────────────────────────────────

@pytest.mark.parametrize("line", [
    ":irc.srv 372 bot :- eve!e@h PRIVMSG #a :.version",
    ":irc.srv 332 bot #a :topic eve!e@h PRIVMSG #a :.version",
    ":irc.srv 372 bot :x!e@h NICK :boss", ":irc.srv 372 bot :x boss!e@h QUIT :bye",
    ":irc.srv 372 bot :x!e@h JOIN #evil", ":irc.srv 372 bot :x!e@h INVITE bot :#evil"])
def test_text_inside_a_server_line_is_not_a_user(bot, line):
    bot._loop = SimpleNamespace(create_task=lambda *a, **k: pytest.fail("ran a command"))
    bot._authed["boss"], before = "e@h", dict(bot._nick_hosts)
    bot._process(line)
    assert bot._nick_hosts == before and bot._authed and not bot._store._users and not bot.out


def test_a_shadow_banned_user_cannot_invite(bot):
    bot._shadow_bans = {"eve"}
    bot._process(":Eve!e@h INVITE bot :#evil")
    assert bot.out == []
    bot._process(":bob!b@h INVITE bot :#ok")
    assert bot.out == ["JOIN #ok"]


def test_failed_logins_from_many_nicks_do_not_fill_the_audit_log(bot, monkeypatch):
    import admin_cmds
    clock, kept = [1000.0], []
    monkeypatch.setattr(admin_cmds, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    monkeypatch.setattr(admin_cmds, "get_hash", lambda: "scrypt$x")
    monkeypatch.setattr(admin_cmds, "verify_password", lambda p, h: False)
    bot._audit = lambda *a: kept.append(a)

    async def guess(i):
        await bot.cmd_auth(f"n{i}", f"n{i}", "guess")
    for i in range(200):
        asyncio.run(guess(i))
    assert len(kept) == 30
    clock[0] += 601
    asyncio.run(guess(999))
    assert kept[-1][2]["not_recorded_before"] == 170
    bot._authed.clear()


# ── reconnecting ───────────────────────────────────────────────────────

@pytest.mark.parametrize("lasted,expected", [(5, [0, 1, 2, 3]), (3600, [0, 0, 0, 0])])
def test_the_wait_grows_while_connections_do_not_last(bot, monkeypatch, lasted, expected):
    import internets
    clock, waits = [1e6], []
    monkeypatch.setattr(internets, "time", SimpleNamespace(
        monotonic=lambda: clock[0], time=time.time))   # asyncio keeps the real one
    monkeypatch.setattr(internets, "_backoff_jittered", lambda n, *a: waits.append(n) or 0)

    class Dead:
        async def readline(self):
            clock[0] += lasted
            if len(waits) == 4:
                bot._stop.set()
                await asyncio.sleep(1)
            return b""

    async def connect():
        bot._reader, bot._connected_at = Dead(), clock[0]
    bot._connect, bot.autoload_modules = connect, lambda: None

    async def quiet():
        pass
    bot.graceful_shutdown = quiet
    asyncio.run(asyncio.wait_for(bot.run(), 20))
    assert waits == expected


# ── lookups ────────────────────────────────────────────────────────────

def test_entropy_takes_any_length_and_stays_out_of_the_log(bot, monkeypatch, caplog):
    monkeypatch.setattr("internets.MODULES_DIR", Path(base.__file__).parent)
    for n in (1, 100, 240, 400):
        assert f"len {n} " in encode._entropy("aA1!" * (n // 4) + "a" * (n % 4))
    assert bot.load_module("encode")[0]
    with caplog.at_level(logging.INFO):
        bot._process(":erin!e@h PRIVMSG bot :.entropy hunter2hunter2")
        bot._process(":erin!e@h PRIVMSG bot :.hash md5 hunter2hunter2")
    assert "hunter2" not in caplog.text and "entropy" in caplog.text


@pytest.mark.parametrize("page", [
    '<a rel="nofollow" class="result__a" href="x">' * 11_000,
    '<a rel="nofollow" class="result__a" href="x">' + " " * 500_000,
    '<a rel="nofollow" class="result__a" href="x">' + "<" * 500_000 + "</a>",
    '<a class="result__snippet">' * 18_000, "<a " + " " * 500_000])
def test_a_hostile_search_page_is_read_quickly(page):
    t = time.monotonic()
    for title in [m[1] for m in search._DDG_RESULT_RE.findall(page)] + search._DDG_SNIPPET_RE.findall(page):
        search._strip(title)
    assert time.monotonic() - t < 2


def test_a_normal_search_page_still_works():
    page = ('<a rel="nofollow" class="result__a" href="//d/?uddg=https%3A%2F%2Fa.b%2Fc">\n The <b>best</b> tea </a>'
            '<a class="result__snippet" href="x"> All <b>about</b>\n tea </a>')
    (href, title), = search._DDG_RESULT_RE.findall(page)
    assert search._extract_ddg_url(href) == "https://a.b/c" and search._strip(title) == "The best tea"
    assert "about" in search._strip(search._DDG_SNIPPET_RE.findall(page)[0])


@pytest.fixture
def http(monkeypatch):
    """A server answering every request with *reply*; records what it was asked."""
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    servers = []

    def make(reply):
        s, asked = socket.create_server(("127.0.0.1", 0)), []
        servers.append(s)

        def serve():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                with c:
                    asked.append(c.recv(4096).decode())
                    c.sendall(reply)
        threading.Thread(target=serve, daemon=True).start()
        return f"http://127.0.0.1:{s.getsockname()[1]}", asked
    yield make
    for s in servers:
        s.close()


def test_plain_http_lookups_do_not_follow_redirects(http, monkeypatch):
    inside, asked = http(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
    away, _ = http(f"HTTP/1.1 302 Found\r\nLocation: {inside}/admin\r\nContent-Length: 0\r\n\r\n".encode())
    assert iss._get_json(away, "ua") is None
    real = ipinfo.requests.get
    monkeypatch.setattr(ipinfo.requests, "get", lambda url, **k: real(away, **k))
    assert "failed" in [getattr(ipinfo, n) for n in dir(ipinfo) if n.endswith("_sync")][0]("8.8.8.8", "ua")
    assert asked == []


# ── a proxy gets the address that was checked ──────────────────────────

def _certificate(name, folder):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    (folder / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "k.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("name,ok", [("site.example", True), ("other.example", False)])
def test_a_proxy_is_given_the_checked_address(tmp_path, monkeypatch, scheme, name, ok):
    pytest.importorskip("cryptography")
    _certificate(name, tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    names, asked = [], []
    ctx.sni_callback = lambda s, n, c: names.append(n)
    proxy = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = proxy.accept()
        asked.append(c.recv(4096).decode())
        try:
            if scheme == "https":
                c.sendall(b"HTTP/1.1 200 ok\r\n\r\n")
                c = ctx.wrap_socket(c, server_side=True)
                asked.append(c.recv(4096).decode())
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")
            c.close()
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    for k in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv(f"{scheme}_proxy", f"http://127.0.0.1:{proxy.getsockname()[1]}")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "c.pem"))
    monkeypatch.setattr(ns, "resolve_safe_ip", lambda host: "93.184.216.34")

    def fetch():
        with ns.safe_open("GET", f"{scheme}://site.example/a?b=1", "ua") as r:
            return r.raw.read(10), r.url
    try:
        if scheme == "https" and not ok:
            with pytest.raises(ns.requests.exceptions.SSLError):   # still checked by name
                fetch()
            return
        assert fetch() == (b"hi", f"{scheme}://site.example/a?b=1")
    finally:
        proxy.close()
    assert "site.example" not in asked[0].split("\r\n")[0] and "93.184.216.34" in asked[0]
    assert "Host: site.example\r\n" in asked[-1]
    assert names == (["site.example"] if scheme == "https" else [])


# ── messages and AI state ──────────────────────────────────────────────

@pytest.mark.parametrize("left_in,goes_to", [("bob", "erin"), ("#a", "#a")])
def test_a_private_tell_is_delivered_in_private(tmp_path, left_in, goes_to):
    b = SimpleNamespace(cfg=configparser.ConfigParser(), _nick="bot", sent=[],
                        rate_limited=lambda n: False, owns_nick=lambda n: True,
                        notice=lambda *a: None)
    b.cfg.read_string(f"[bot]\ncommand_prefix = .\n[tell]\nfile = {tmp_path / 't.json'}\n")
    b.privmsg = lambda to, msg: b.sent.append(to)
    m = TellModule(b)
    m.on_load()
    asyncio.run(m.cmd_tell("bob", left_in, "erin the key is under the mat"))
    m.on_raw(":erin!e@h PRIVMSG #a :hi")
    assert b.sent == [goes_to]


def test_nothing_kept_about_someone_who_opted_out_is_used(tmp_path):
    s = ClaudeState(tmp_path / "c.json")
    s.add_fact("erin", "I like tea")
    s.set_pref("erin", "tz", "Europe/Paris")
    s.set_persona("#a", "a pirate", "erin")
    s.log_line("#a", "Erin", "my address is")
    s.log_line("#a", "bob", "hi")
    s.hidden = lambda n: n.lower() == "erin"
    assert s.get_facts("erin") == [] and s.get_pref("erin", "tz") is None
    assert s.persona_for("#a", "erin") == (None, None)
    assert [r[1] for r in s.recent("#a")] == ["bob"]
    s.drop_hidden_lines()
    assert "address" not in repr(s.backlog)
    s.hidden = lambda n: False                       # .optin: what they saved is back
    assert s.get_facts("erin") == ["I like tea"] and s.get_pref("erin", "tz")


def test_a_timed_out_call_keeps_its_place_until_it_ends():
    running, most, gate = [], [0], threading.Event()

    def call():
        running.append(1)
        most[0] = max(most[0], len(running))
        gate.wait(5)
        running.pop()
        raise RuntimeError("nobody is waiting for this")

    async def go():
        slots = asyncio.Semaphore(3)

        async def one():
            try:
                await asyncio.wait_for(base.in_slot(slots, call), 0.2)
            except asyncio.TimeoutError:
                pass
        await asyncio.gather(*[one() for _ in range(9)])
        assert len(running) == 3 and slots.locked()
        gate.set()
        await asyncio.sleep(0.3)
        assert not slots.locked()
        with pytest.raises(RuntimeError):
            await base.in_slot(slots, call)
    asyncio.run(go())
    assert most[0] == 3
