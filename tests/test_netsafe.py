"""Tests for the shared SSRF-safe fetch (modules._netsafe).

getaddrinfo is monkeypatched so checks are deterministic and offline.  The
core guarantees: block all non-public ranges (incl IPv4-mapped-IPv6),
reject if ANY DNS answer is private (rebinding defense), and re-validate +
re-pin every redirect hop so a 3xx to an internal host is refused.
"""
from __future__ import annotations

import ipaddress
import socket

import pytest

import modules._netsafe as ns


class TestIpBlocked:
    @pytest.mark.parametrize("ip", [
        "127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254",
        "::1", "fe80::1", "fc00::1", "::ffff:10.0.0.1", "224.0.0.1", "0.0.0.0",
        "100.64.0.1", "100.100.100.200", "::ffff:100.64.0.1", "2002:7f00:1::", "198.18.0.1",
    ])
    def test_blocked(self, ip):
        assert ns.ip_is_blocked(ipaddress.ip_address(ip))

    @pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111",
                                    "100.63.255.255", "100.128.0.1", "2002:808:808::"])
    def test_allowed(self, ip):
        assert not ns.ip_is_blocked(ipaddress.ip_address(ip))


class TestResolveSafeIp:
    def test_literal_internal_blocked(self):
        assert ns.resolve_safe_ip("127.0.0.1") is None
        assert ns.resolve_safe_ip("::ffff:10.0.0.1") is None   # mapped-address bypass
        assert ns.resolve_safe_ip("169.254.169.254") is None

    def test_literal_public_ok(self):
        assert ns.resolve_safe_ip("8.8.8.8") == "8.8.8.8"

    def test_metadata_host_blocked(self):
        assert ns.resolve_safe_ip("metadata.google.internal") is None

    def test_any_private_answer_blocks(self, monkeypatch):
        # one public + one private answer -> reject (DNS rebinding defense)
        monkeypatch.setattr(ns, "_orig_getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 0))])
        assert ns.resolve_safe_ip("rebind.test") is None

    def test_all_public_picks_first(self, monkeypatch):
        monkeypatch.setattr(ns, "_orig_getaddrinfo", lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))])
        assert ns.resolve_safe_ip("ok.test") == "93.184.216.34"


class TestSafeOpen:
    def test_internal_literal_raises(self):
        with pytest.raises(ns.SSRFBlocked):
            with ns.safe_open("GET", "http://127.0.0.1/x", "ua"):
                pass

    def test_bad_scheme_raises(self):
        with pytest.raises(ns.SSRFBlocked):
            with ns.safe_open("GET", "file:///etc/passwd", "ua"):
                pass

    def test_redirect_to_internal_blocked(self, monkeypatch):
        # public host -> 302 -> metadata IP; safe_open must re-validate the hop.
        monkeypatch.setattr(ns, "_orig_getaddrinfo", lambda host, *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "",
             ("93.184.216.34" if host == "example.com" else "169.254.169.254", 0))])

        class Resp:
            is_redirect = True
            is_permanent_redirect = False
            headers = {"Location": "http://169.254.169.254/latest/meta-data/"}
            def close(self): pass

        class Sess:
            def mount(self, *a): pass
            def request(self, *a, **k): return Resp()
            def close(self): pass

        monkeypatch.setattr(ns.requests, "Session", lambda: Sess())
        with pytest.raises(ns.SSRFBlocked):
            with ns.safe_open("GET", "https://example.com/a", "ua"):
                pass


# ── the checked host is the connected host ───────────────────────────

@pytest.fixture
def web(monkeypatch):
    """A page on 127.0.0.1, which the guard must never let a request reach."""
    import http.server
    import threading
    for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"internal")

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port, seen
    srv.shutdown()
    srv.server_close()


def _dns(monkeypatch, table):
    """Names in *table* resolve to it; the port is kept.  Literals pass through."""
    real = socket.getaddrinfo.__globals__["_orig_getaddrinfo"]

    def fake(host, port, *a, **k):
        if isinstance(host, bytes):
            host = host.decode()
        return real(table.get(host, host if host[0].isdigit() else "192.0.2.1"), port, *a, **k)
    monkeypatch.setattr(ns, "_orig_getaddrinfo", fake)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:{p}\\@93.184.216.34/x",
    "http://127.0.0.1:{p}\\@93.184.216.34/../admin?x=1",
    "http://public.test%2eevil.test:{p}/",
    "http://fa\u00df.test:{p}/",
    "http://127.0.0.1%2f@93.184.216.34:{p}/",
    "http://93.184.216.34@127.0.0.1:{p}/",
])
def test_no_url_spelling_reaches_an_internal_host(web, monkeypatch, url):
    port, seen = web
    _dns(monkeypatch, {"public.test": "93.184.216.34", "fa\u00df.test": "93.184.216.34",
                       "public.test.evil.test": "127.0.0.1", "xn--fa-hia.test": "127.0.0.1"})
    url = url.format(p=port)
    try:
        with ns.safe_open("GET", url, "ua", timeout=1) as r:
            r.content
    except (ns.SSRFBlocked, ns.requests.RequestException):
        pass
    assert seen == []


@pytest.mark.parametrize("url", ["http://127.0.0.1:1\\@93.184.216.34/", "http://a%2eb.test/"])
def test_preflight_uses_the_same_parser(monkeypatch, url):
    _dns(monkeypatch, {"a": "93.184.216.34", "a%2eb.test": "93.184.216.34"})
    assert not ns.url_is_safe(url)


def test_a_pinned_request_cannot_look_up_another_name(monkeypatch):
    """Second layer: whatever the parsers say, only the checked host resolves."""
    monkeypatch.setattr(ns._pin, "map", {"ok.test": "192.0.2.9"}, raising=False)
    monkeypatch.setattr(ns._pin, "strict", True, raising=False)
    assert socket.getaddrinfo("ok.test", 80)[0][4][0] == "192.0.2.9"
    with pytest.raises(OSError):
        socket.getaddrinfo("127.0.0.1", 80)


@pytest.mark.parametrize("url", ["http://good.test:{p}/a?b=c", "http://GOOD.test.:{p}/a?b=c",
                                 "http://b\u00fccher.test:{p}/a?b=c", "http://u:p@good.test:{p}/a?b=c"])
def test_ordinary_links_still_work(web, monkeypatch, url):
    port, seen = web
    _dns(monkeypatch, {n: "127.0.0.1" for n in
                       ("good.test", "good.test.", "xn--bcher-kva.test")})
    monkeypatch.setattr(ns, "ip_is_blocked", lambda ip: False)
    with ns.safe_open("GET", url.format(p=port), "ua", timeout=2) as r:
        assert r.content == b"internal"
    assert seen == ["/a?b=c"]
    assert not getattr(ns._pin, "map", None)
