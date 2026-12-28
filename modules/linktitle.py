"""Passive URL title announcer - shows page titles when users post links.

Watches channel messages for links (with or without http://) and announces the
page title.
YouTube links use the free oembed endpoint for title + channel; when a
youtube_key is configured, the Data API adds duration/views/likes.

SSRF: every user-posted URL goes through _netsafe.safe_open (DNS-pinned,
redirect-validated) so the bot cannot be aimed at internal services.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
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

_TITLE_MAX_BYTES = 768 * 1024
_BADGE_MAX_BYTES = 64 * 1024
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


def _fetch_nyt_oembed(url: str, ua: str) -> str | None:
    """NYT serves bots a stub page titled "nytimes.com"; ask its oEmbed API."""
    try:
        data = fetch_json("https://www.nytimes.com/svc/oembed/json/",
                          params={"url": url}, ua=ua, timeout=_FETCH_TIMEOUT)
        return strip_ctrl(data.get("title", ""), _TITLE_MAX_LEN) or None
    except Exception as e:
        log.info("linktitle: nyt oembed: %s", type(e).__name__)
        return None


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
    """True when a page below the root is "titled" with just its domain."""
    from urllib.parse import urlparse
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    return (parts.path not in ("", "/")
            and title.lower() in (host, host.removeprefix("www.")))


def _fetch_title_sync(url: str, ua: str) -> str | None:
    """Fetch a page and extract its <title> or og:title. Returns None on failure."""
    try:
        with safe_open("GET", url, ua, follow_redirects=True,
                       timeout=_FETCH_TIMEOUT) as resp:
            if resp.status_code >= 400:
                # An error or bot-block page's title says nothing about the link.
                log.info("linktitle: %s returned HTTP %d", url, resp.status_code)
                return None
            ct = resp.headers.get("content-type", "")
            if "text/html" not in ct and "application/xhtml" not in ct:
                return None
            raw = resp.raw.read(_TITLE_MAX_BYTES, decode_content=True)
            final_url = resp.url or url
    except SSRFBlocked:
        return None
    except requests.RequestException as e:
        log.debug("linktitle: fetch %s: %s", url, e)
        return None
    parser = _TitleParser()
    try:
        parser.feed(raw.decode("utf-8", errors="replace"))
    except Exception:
        pass
    title = parser.best_title(_host_of(final_url))
    if not title or _is_domain_stub(title, final_url):
        return None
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

    def _should_skip(self, channel: str, url: str) -> bool:
        now = time.monotonic()
        if now - self._last.get(channel, 0) < _COOLDOWN:
            return True
        url_key = f"{channel}\0{url}"
        if now - self._seen_urls.get(url_key, 0) < _DEDUP_TTL:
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
                    log.info("linktitle: skipping %s (cooldown/dedup)", url)
                    continue
                self._mark(target, url)
                log.info("linktitle: announcing %s in %s", url, target)
                task = asyncio.ensure_future(self._announce(target, url))
                task.add_done_callback(self._task_done)
        except Exception as e:
            log.warning("linktitle: on_raw error: %s", e)

    @staticmethod
    def _task_done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            log.warning("linktitle: announce failed: %s", exc)

    async def _announce(self, channel: str, url: str) -> None:
        yt_match = _RE_YT.search(url)
        if yt_match:
            if self._yt_key:
                result = await asyncio.to_thread(
                    _fetch_yt_api, yt_match.group(1), self._yt_key, self._ua)
                if result:
                    self.bot.privmsg(channel, result)
                    return
            result = await asyncio.to_thread(_fetch_yt_oembed, url, self._ua)
            if result:
                self.bot.privmsg(channel, result)
                return
        host = _host_of(url)
        title = None
        if host == "nytimes.com" or host.endswith(".nytimes.com"):
            title = await asyncio.to_thread(_fetch_nyt_oembed, url, self._ua)
        abuse_user = _RE_ABUSEIPDB_USER.match(url)
        if abuse_user:
            title = await asyncio.to_thread(
                _fetch_abuseipdb_user, abuse_user.group(1), self._ua)
        if not title:
            title = await asyncio.to_thread(_fetch_title_sync, url, self._ua)
        if title:
            self.bot.privmsg(channel, f"\x02Link\x02 {title}")

    def help_lines(self, prefix: str) -> list[str]:
        return [help_row(prefix, "(passive)", "Shows page titles for URLs posted in channels")]


def setup(bot: object) -> LinkTitleModule:
    return LinkTitleModule(bot)  # type: ignore[arg-type]
