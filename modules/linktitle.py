"""Passive URL title announcer - shows page titles when users post links.

Watches channel messages for links (with or without http://) and announces the
page title.
YouTube links use the free oembed endpoint for title + channel; when a
youtube_key is configured, the Data API adds duration/views/likes. Other sites
that block bots go through their oEmbed API (``_OEMBED``), and failing that the
words in the link itself are shown, marked "(from the link)".

SSRF: every user-posted URL goes through _netsafe.safe_open (DNS-pinned,
redirect-validated) so the bot cannot be aimed at internal services.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

import requests
from .base import BotModule, cred, fetch_json, find_urls, help_row, strip_ctrl
from ._netsafe import SSRFBlocked, safe_open

log = logging.getLogger("internets.linktitle")

_RE_PRIVMSG = re.compile(r"^:([^!\s]+)![^\s]+\s+PRIVMSG\s+(\S+)\s+:(.*)$")

_RE_YT = re.compile(
    r"(?:youtube\.com/watch\?[^\s]*v=|youtu\.be/|youtube\.com/shorts/)"
    r"([A-Za-z0-9_-]{11})",
)

_RE_ABUSEIPDB_USER = re.compile(
    r"^https?://(?:www\.)?abuseipdb\.com/user/(\d{1,12})(?:[/?#]|$)", re.IGNORECASE)
_RE_BADGE_COUNT = re.compile(r">\s*([\d,]+)\s+IPs?\s+Reported\s*<")

_MAX_FETCHES = 4   # at once; further links are skipped, not queued
_TITLE_MAX_BYTES = 768 * 1024
_BADGE_MAX_BYTES = 64 * 1024

# Sites whose pages show bots a stub or a block, but which publish titles
# through a keyless oEmbed endpoint.
_OEMBED = {
    "nytimes.com": "https://www.nytimes.com/svc/oembed/json/",
    "reddit.com": "https://www.reddit.com/oembed",
    "x.com": "https://publish.x.com/oembed",
    "twitter.com": "https://publish.x.com/oembed",
    "bsky.app": "https://embed.bsky.app/oembed",
    "tiktok.com": "https://www.tiktok.com/oembed",
    "vimeo.com": "https://vimeo.com/api/oembed.json",
    "soundcloud.com": "https://soundcloud.com/oembed",
}
# 404 and 410 are left out: a dead link must not be given a title.
_REFUSED = frozenset({401, 402, 403, 405, 406, 429, 451, 503})
_RE_CHALLENGE = re.compile(
    r"(?:just a moment|attention required|access(?: to this page has been)? denied|"
    r"are you a robot|robot or human|verify(?:ing)? (?:that )?you are (?:a )?human|"
    r"security check(?:point)?|tiktok - make your day)[\s.!?]*(?:\| cloudflare)?", re.IGNORECASE)
_RE_POST_TEXT = re.compile(r"<p\b[^>]*>(.*?)</p>", re.DOTALL | re.IGNORECASE)
_RE_TAG = re.compile(r"<[^<>]+>")
_FETCH_TIMEOUT = 8
_COOLDOWN = 3.0
_DEDUP_TTL = 300.0
_MAX_URLS_PER_MSG = 3
_TITLE_MAX_LEN = 300

_DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")

_IGNORE_HOSTS = frozenset({
    "localhost", "127.0.0.1", "0.0.0.0", "[::1]",
})

_IGNORE_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico",
    ".mp3", ".mp4", ".webm", ".ogg", ".flac", ".wav", ".avi", ".mkv", ".mov",
    ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z", ".rar",
    ".pdf", ".exe", ".dmg", ".iso", ".bin", ".deb", ".rpm",
})


class _TitleParser(HTMLParser):
    """Collect <title>, og:title, twitter:title and og:site_name."""

    def __init__(self) -> None:
        super().__init__()
        self._in_title = False
        self._chunks: list[str] = []
        self._title_done = False
        self._meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title" and not self._title_done:
            self._in_title = True
        elif tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:title", "twitter:title", "og:site_name") and a.get("content"):
                self._meta.setdefault(key, a["content"])

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self._title_done = True

    @staticmethod
    def _clean(raw: str) -> str:
        return re.sub(r"\s+", " ", html.unescape(raw)).strip()

    def best_title(self, host: str = "") -> str:
        """The first candidate that says more than the site's own name.

        Many sites put only their name in og:title (or in <title>, with the
        real headline in the meta tags), so neither source wins outright.
        """
        def squash(s: str) -> str:
            return re.sub(r"[^a-z0-9]", "", s.lower())

        labels = host.lower().split(".")
        site = {squash(self._meta.get("og:site_name", "")), squash(host),
                squash(host.removeprefix("www.")),
                squash(labels[-2] if len(labels) > 1 else host)} - {""}
        found = [t for t in (self._clean(c) for c in (
            "".join(self._chunks), self._meta.get("og:title", ""),
            self._meta.get("twitter:title", ""))) if t]
        for title in found:
            if squash(title) not in site:
                return title
        return found[0] if found else ""

    @property
    def title(self) -> str:
        return self.best_title()


def _fmt_duration(iso: str) -> str:
    m = _DURATION_RE.match(iso or "")
    if not m:
        return "?"
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    if h:
        return f"{h}:{mi:02d}:{s:02d}"
    return f"{mi}:{s:02d}"


def _fetch_yt_oembed(url: str, ua: str) -> str | None:
    """Fetch YouTube title + channel via the free oembed endpoint (no key)."""
    try:
        data = fetch_json(
            "https://www.youtube.com/oembed",
            params={"url": url, "format": "json"},
            ua=ua,
            timeout=_FETCH_TIMEOUT,
        )
        title = strip_ctrl(data.get("title", ""), _TITLE_MAX_LEN)
        if not title:
            return None
        channel = strip_ctrl(data.get("author_name", ""), 80)
        parts = [f"\x02YouTube\x02 {title}"]
        if channel:
            parts.append(f"by {channel}")
        return " | ".join(parts)
    except Exception as e:
        log.debug("linktitle: yt oembed: %s", e)
        return None


def _fetch_yt_api(vid_id: str, key: str, ua: str) -> str | None:
    """Fetch YouTube video details via Data API (enriched: duration/views/likes)."""
    try:
        vids = fetch_json(
            "https://www.googleapis.com/youtube/v3/videos",
            params={
                "part": "snippet,contentDetails,statistics",
                "id": vid_id, "key": key,
            },
            ua=ua,
            timeout=_FETCH_TIMEOUT,
        ).get("items", [])
        if not vids:
            return None
        v = vids[0]
        title = strip_ctrl(v.get("snippet", {}).get("title", ""), _TITLE_MAX_LEN)
        if not title:
            return None
        duration = _fmt_duration(v.get("contentDetails", {}).get("duration", ""))
        stats = v.get("statistics", {})
        views = f"{int(stats.get('viewCount', 0)):,}"
        likes = f"{int(stats.get('likeCount', 0)):,}"
        channel = strip_ctrl(v.get("snippet", {}).get("channelTitle", ""), 80)
        parts = [f"\x02YouTube\x02 {title}"]
        if channel:
            parts.append(f"by {channel}")
        parts.append(f"({duration})")
        parts.append(f"\x02Views\x02 {views}")
        parts.append(f"\x0303\x02[+]\x02\x03 {likes} likes")
        return " | ".join(parts)
    except Exception as e:
        log.debug("linktitle: yt api: %s", e)
        return None


def _on_site(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _fetch_oembed(endpoint: str, url: str, ua: str) -> str | None:
    """Title and author from a site's oEmbed API; post text if it has no title."""
    try:
        data = fetch_json(endpoint, params={"url": url, "format": "json"},
                          ua=ua, timeout=_FETCH_TIMEOUT)
        title = str(data.get("title") or "")
        if not title:   # X and Bluesky put the post in the embed markup
            m = _RE_POST_TEXT.search(str(data.get("html") or ""))
            title = html.unescape(_RE_TAG.sub(" ", m.group(1))) if m else ""
        title = strip_ctrl(" ".join(title.split()), _TITLE_MAX_LEN)
        author = strip_ctrl(" ".join(str(data.get("author_name") or "").split()), 80)
    except Exception as e:
        log.info("linktitle: oembed %s: %s", _host_of(endpoint), type(e).__name__)
        return None
    if not title:
        return None
    author = re.sub(r"^by\s+", "", author, flags=re.IGNORECASE)   # NYT: "By Name"
    if not author or author.lower() in title.lower():
        return title
    return f"{title} | by {author}"


def _slug_title(url: str) -> str | None:
    """Words from the link itself, for sites that refuse the bot.

    Labelled as such, so it is never mistaken for the page's own title.
    """
    from urllib.parse import unquote, urlparse
    best: list[str] = []
    for part in urlparse(url).path.split("/"):
        part = re.sub(r"\.(?:html?|php|aspx?)$", "", unquote(part), flags=re.IGNORECASE)
        words = [w for w in re.split(r"[-_+\s]+", part) if w]
        # Drop ids: long digit runs, and long tokens mixing letters and digits.
        words = [w for w in words if not re.fullmatch(r"\d{5,}", w)
                 and not (len(w) >= 8 and re.search(r"\d", w) and re.search(r"[a-zA-Z]", w))]
        if len(words) > len(best):
            best = words
    if sum(w.isalpha() for w in best) < 3:
        return None
    host = _host_of(url).removeprefix("www.")
    return strip_ctrl(f"{host}: {' '.join(best)} (from the link)", _TITLE_MAX_LEN)


def _fetch_abuseipdb_user(user_id: str, ua: str) -> str | None:
    """Profiles sit behind a Cloudflare challenge; the public badge does not."""
    try:
        with safe_open("GET", f"https://www.abuseipdb.com/contributor/{user_id}.svg",
                       ua, timeout=_FETCH_TIMEOUT) as resp:
            if resp.status_code != 200:
                log.info("linktitle: abuseipdb badge HTTP %d", resp.status_code)
                return None
            raw = resp.raw.read(_BADGE_MAX_BYTES, decode_content=True)
    except (SSRFBlocked, requests.RequestException) as e:
        log.info("linktitle: abuseipdb badge: %s", type(e).__name__)
        return None
    m = _RE_BADGE_COUNT.search(raw.decode("utf-8", errors="replace"))
    if not m:
        return None
    return f"AbuseIPDB contributor #{user_id} - {m.group(1)} IPs reported"


def _is_domain_stub(title: str, url: str) -> bool:
    """True when a page below the root is "titled" with just its domain or name."""
    from urllib.parse import urlparse
    parts = urlparse(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return (parts.path not in ("", "/")
            and title.lower().removeprefix("www.") in (host, *host.split(".")[-2:-1]))


def _fetch_title_sync(url: str, ua: str) -> str | None:
    """Fetch a page and extract its <title> or og:title. Returns None on failure."""
    try:
        with safe_open("GET", url, ua, follow_redirects=True,
                       timeout=_FETCH_TIMEOUT) as resp:
            if resp.status_code >= 400:
                # An error or bot-block page's title says nothing about the link.
                log.info("linktitle: %s returned HTTP %d", _host_of(url), resp.status_code)
                return _slug_title(url) if resp.status_code in _REFUSED else None
            ct = resp.headers.get("content-type", "")
            if "text/html" not in ct and "application/xhtml" not in ct:
                return None
            raw = resp.raw.read(_TITLE_MAX_BYTES, decode_content=True)
            final_url = resp.url or url
    except SSRFBlocked:
        return None
    except requests.RequestException as e:
        log.info("linktitle: fetch %s: %s", _host_of(url), type(e).__name__)
        return _slug_title(url)   # some sites just drop the connection
    parser = _TitleParser()
    try:
        parser.feed(raw.decode("utf-8", errors="replace"))
    except Exception:
        pass
    title = parser.best_title(_host_of(final_url))
    if not title or _is_domain_stub(title, final_url) or _RE_CHALLENGE.fullmatch(title):
        return _slug_title(url)
    return strip_ctrl(title, _TITLE_MAX_LEN)


def _host_of(url: str) -> str:
    try:
        from urllib.parse import urlparse
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _ext_of(url: str) -> str:
    try:
        from urllib.parse import urlparse
        path = urlparse(url).path.lower()
        dot = path.rfind(".")
        if dot != -1:
            return path[dot:]
    except Exception:
        pass
    return ""


class LinkTitleModule(BotModule):
    """Passive URL title announcer for channel messages."""

    COMMANDS: dict[str, str] = {}

    def on_load(self) -> None:
        from .base import cred as _cred
        self._ua: str = _cred(self.bot.cfg, "weather_user_agent",
                              "weather", "user_agent", "Internets/1.0")
        self._yt_key: str = _cred(self.bot.cfg, "youtube_key", "youtube", "youtube_key")
        self._prefix: str = self.bot.cfg["bot"].get("command_prefix", ".")
        self._last: dict[str, float] = {}
        self._seen_urls: dict[str, float] = {}
        # Its own threads: anyone can post links, and logins, state files and
        # every other lookup need the shared pool.
        self._fetching = 0
        self._pool = ThreadPoolExecutor(_MAX_FETCHES, thread_name_prefix="linktitle")

    def on_unload(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _should_skip(self, channel: str, url: str) -> bool:
        now = time.monotonic()
        if now - self._last.get(channel, float("-inf")) < _COOLDOWN:
            return True
        url_key = f"{channel}\0{url}"
        if now - self._seen_urls.get(url_key, float("-inf")) < _DEDUP_TTL:
            return True
        if _host_of(url) in _IGNORE_HOSTS:
            return True
        if _ext_of(url) in _IGNORE_EXTS:
            return True
        return False

    def _mark(self, channel: str, url: str) -> None:
        now = time.monotonic()
        self._last[channel] = now
        self._seen_urls[f"{channel}\0{url}"] = now
        if len(self._seen_urls) > 500:
            cutoff = now - _DEDUP_TTL
            self._seen_urls = {k: v for k, v in self._seen_urls.items()
                               if v > cutoff}

    def on_raw(self, line: str) -> None:
        try:
            m = _RE_PRIVMSG.match(line)
            if not m:
                return
            nick, target, text = m.group(1), m.group(2), m.group(3)
            if not target.startswith(("#", "&", "+", "!")):
                return
            if nick.lower() == self.bot._nick.lower():
                return
            if text.startswith(self._prefix):
                return
            if text.startswith("\x01"):
                return
            urls = find_urls(text)
            if not urls:
                return
            for url in urls[:_MAX_URLS_PER_MSG]:
                if self._should_skip(target, url):
                    log.info("linktitle: skipping %s (cooldown/dedup)", _host_of(url))
                    continue
                if self._fetching >= _MAX_FETCHES:
                    log.info("linktitle: busy, skipping %s", _host_of(url))
                    continue
                self._mark(target, url)
                log.info("linktitle: announcing a link to %s", _host_of(url))
                task = asyncio.ensure_future(self._announce(target, url))
                self._fetching += 1
                task.add_done_callback(self._task_done)
        except Exception as e:
            log.warning("linktitle: on_raw error: %s", e)

    async def _fetch(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    def _task_done(self, task: asyncio.Task) -> None:
        self._fetching -= 1
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            log.warning("linktitle: announce failed: %s", exc)

    async def _announce(self, channel: str, url: str) -> None:
        yt_match = _RE_YT.search(url)
        if yt_match:
            if self._yt_key:
                result = await self._fetch(
                    _fetch_yt_api, yt_match.group(1), self._yt_key, self._ua)
                if result:
                    self.bot.privmsg(channel, result)
                    return
            result = await self._fetch(_fetch_yt_oembed, url, self._ua)
            if result:
                self.bot.privmsg(channel, result)
                return
        host = _host_of(url)
        title = None
        endpoint = next((e for d, e in _OEMBED.items() if _on_site(host, d)), None)
        if endpoint:
            title = await self._fetch(_fetch_oembed, endpoint, url, self._ua)
        abuse_user = _RE_ABUSEIPDB_USER.match(url)
        if abuse_user:
            title = await self._fetch(
                _fetch_abuseipdb_user, abuse_user.group(1), self._ua)
        if not title:
            title = await self._fetch(_fetch_title_sync, url, self._ua)
        if title:
            self.bot.privmsg(channel, f"\x02Link\x02 {title}")

    def help_lines(self, prefix: str) -> list[str]:
        return [help_row(prefix, "(passive)", "Shows page titles for URLs posted in channels")]


def setup(bot: object) -> LinkTitleModule:
    return LinkTitleModule(bot)  # type: ignore[arg-type]
