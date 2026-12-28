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


@pytest.mark.parametrize("url,want", [
    ("https://stackoverflow.com/questions/11227809/why-is-sorting-faster",
     "stackoverflow.com: why is sorting faster (from the link)"),
    ("https://www.nytimes.com/2026/12/22/movies/clint-eastwood-dead.html",
     "nytimes.com: clint eastwood dead (from the link)"),
    ("https://n.example/a-big-story-12345678-a1b2c3d4e5", "n.example: a big story (from the link)"),
    ("https://n.example/top-10-lists-of-2026", "n.example: top 10 lists of 2026 (from the link)"),
    ("https://n.example/one-two%0d%0aQUIT-three", "n.example: one two QUIT three (from the link)"),
    ("https://www.abuseipdb.com/user/185881", None),
    ("https://n.example/about-us", None),
    ("https://n.example/", None)])
def test_slug_title(url, want):
    assert linktitle._slug_title(url) == want


def _page(monkeypatch, status, body):
    from contextlib import nullcontext
    from types import SimpleNamespace
    url = "https://www.site.example/news/a-big-story"
    resp = SimpleNamespace(status_code=status, headers={"content-type": "text/html"},
                           url=url, raw=SimpleNamespace(read=lambda *a, **k: body))
    monkeypatch.setattr(linktitle, "safe_open", lambda *a, **k: nullcontext(resp))
    return linktitle._fetch_title_sync(url, "ua")


@pytest.mark.parametrize("status,title,want", [
    (200, b"Real Title", "Real Title"),
    (200, b"Access denied by design: a history", "Access denied by design: a history"),
    (200, b"Just a moment...", "site.example: a big story (from the link)"),
    (200, b"Attention Required! | Cloudflare", "site.example: a big story (from the link)"),
    (200, b"Site", "site.example: a big story (from the link)"),
    (403, b"x", "site.example: a big story (from the link)"),
    (404, b"x", None), (500, b"x", None)])
def test_fallback_only_when_the_site_refuses(monkeypatch, status, title, want):
    assert _page(monkeypatch, status, b"<title>" + title + b"</title>") == want


@pytest.mark.parametrize("data,want", [
    ({"title": "A post", "author_name": "al"}, "A post | by al"),
    ({"title": "Headline"}, "Headline"),
    ({"title": "Headline", "author_name": "By Al B"}, "Headline | by Al B"),
    ({"title": "Song by Al", "author_name": "Al"}, "Song by Al"),
    ({"html": '<blockquote><p lang="en">hi &amp; <a href="x">bye</a><br>now</p>', "author_name": "al"},
     "hi & bye now | by al"),
    ({"author_name": "al"}, None), ([], None)])
def test_oembed(monkeypatch, data, want):
    monkeypatch.setattr(linktitle, "fetch_json", lambda *a, **k: data)
    assert linktitle._fetch_oembed("https://e.example/o", "https://e.example/1", "ua") == want


def test_oembed_host_match_is_exact_or_subdomain():
    assert linktitle._on_site("old.reddit.com", "reddit.com")
    assert not linktitle._on_site("netflix.com", "x.com")
