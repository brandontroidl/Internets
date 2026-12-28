"""Scheme-less link detection and page-title choice."""

import pytest

from modules import linktitle
from modules.base import find_urls
from modules.linktitle import _TitleParser, _is_domain_stub


@pytest.mark.parametrize("text,urls", [
    ("see example.com.", ["https://example.com"]),
    ("www.example.pl ok", ["https://www.example.pl"]),
    ("(github.com/a/b)", ["https://github.com/a/b"]),
    ("http://x.org/a_(b)", ["http://x.org/a_(b)"]),
    ("youtu.be/dQw4w9WgXcQ", ["https://youtu.be/dQw4w9WgXcQ"]),
    ("mail me@example.com", []),
    ("edit setup.py and README.md, e.g. v2.4.0", []),
    ("ftp://example.com/x", []),
])
def test_find_urls(text, urls):
    assert find_urls(text) == urls


@pytest.mark.parametrize("page,host,title", [
    ('<title>Real Headline - Acme</title><meta property="og:title" content="Acme">',
     "www.acme.com", "Real Headline - Acme"),
    ('<title>Acme</title><meta property="og:title" content="Real Headline">',
     "acme.com", "Real Headline"),
    ('<meta property="og:site_name" content="The Daily"><title>The Daily</title>'
     '<meta name="twitter:title" content="Big News">', "td.example", "Big News"),
    ("<title>Acme</title>", "acme.com", "Acme"),
])
def test_best_title(page, host, title):
    p = _TitleParser()
    p.feed(page)
    assert p.best_title(host) == title


@pytest.mark.parametrize("title,url,stub", [
    ("nytimes.com", "https://www.nytimes.com/2026/a.html", True),
    ("nytimes.com", "https://www.nytimes.com/", False),
    ("A Headline", "https://www.nytimes.com/2026/a.html", False),
])
def test_domain_stub(title, url, stub):
    assert _is_domain_stub(title, url) is stub


@pytest.mark.parametrize("url,user", [
    ("https://www.abuseipdb.com/user/185881", "185881"),
    ("http://abuseipdb.com/user/185881?x=1", "185881"),
    ("https://www.abuseipdb.com/user/abc", None),
    ("https://www.abuseipdb.com/check/192.0.2.1", None),
    ("https://evil.example/https://www.abuseipdb.com/user/1", None)])
def test_abuseipdb_user_links(url, user):
    m = linktitle._RE_ABUSEIPDB_USER.match(url)
    assert (m.group(1) if m else None) == user


@pytest.mark.parametrize("status,svg,want", [
    (200, b"<text>10,251           IPs\n         Reported</text>",
     "AbuseIPDB contributor #7 - 10,251 IPs reported"),
    (200, b"<text>AbuseIPDB</text>", None),
    (404, b"<text>1 IPs Reported</text>", None)])
def test_abuseipdb_badge(monkeypatch, status, svg, want):
    from contextlib import nullcontext
    from types import SimpleNamespace
    resp = SimpleNamespace(status_code=status,
                           raw=SimpleNamespace(read=lambda *a, **k: svg))
    monkeypatch.setattr(linktitle, "safe_open", lambda *a, **k: nullcontext(resp))
    assert linktitle._fetch_abuseipdb_user("7", "ua") == want
