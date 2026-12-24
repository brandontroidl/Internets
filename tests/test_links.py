"""Scheme-less link detection and page-title choice."""

import pytest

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
