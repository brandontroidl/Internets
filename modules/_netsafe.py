"""Shared SSRF-safe HTTP fetch with DNS-TOCTOU pinning.

Used by any module that fetches a user-influenceable URL, such as probe,
linktitle, urls and the scinews article reader.  The guard:

  * resolves the host and rejects if ANY answer is private / loopback /
    link-local / metadata / ULA / IPv4-mapped (rebinding all-answers check);
  * connects to the EXACT validated IP by pinning DNS resolution for the
    calling thread, so urllib3 cannot independently re-resolve the name to a
    different (internal) address between the check and the connect.  The real
    hostname is still used for the request, so SNI / TLS verification / Host
    all work normally;
  * re-resolves + re-validates + re-pins every redirect hop;
  * checks the URL exactly as the HTTP library will send it.  Two parsers can
    disagree about which host "http://a\\@b/" names, so there is only one here,
    and while a pin is set no other name or address can be looked up at all.

Why thread-local DNS pinning instead of an IP-literal adapter: under
requests 2.34 / urllib3 2.7 the HTTPAdapter ``server_hostname`` override does
not propagate, so connecting to an IP literal fails TLS SNI (handshake
failure).  Pinning ``socket.getaddrinfo`` keeps the hostname intact while
still forcing the connection to the validated IP.  The global wrapper is a
no-op unless the current thread has set a pin, so it does not affect any
other code path (and aiohttp uses the loop resolver, not this).
"""
from __future__ import annotations

import logging
import socket
import threading
from contextlib import contextmanager
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import HTTPError as _TransportError
from urllib3.util import parse_url

import ipaddress

log = logging.getLogger("internets.netsafe")

DEFAULT_MAX_REDIRECTS = 5
DEFAULT_TIMEOUT = 10   # connecting, and each read
DEFAULT_TOTAL = 20     # the whole request, redirects included
METADATA_HOSTS = frozenset({"169.254.169.254", "fd00:ec2::254", "metadata.google.internal"})


class SSRFBlocked(Exception):
    """Raised when a URL/host fails the SSRF guard (unsafe IP, bad scheme, hop limit)."""


def ip_is_blocked(ip: ipaddress._BaseAddress) -> bool:
    """True for any address that is not an ordinary public one.

    That includes 100.64.0.0/10, which carriers and Tailscale use internally
    and one cloud serves its metadata on.  An IPv6 address that carries an
    IPv4 one (mapped, or 6to4) is judged by the IPv4 one as well.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is not None:
            return ip_is_blocked(inner)
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    )


# ── thread-local DNS pin (closes the resolve/connect TOCTOU) ──────────────
_pin = threading.local()
_orig_getaddrinfo = socket.getaddrinfo


def _pinning_getaddrinfo(host, *args, **kwargs):
    pins = getattr(_pin, "map", None)
    if pins:
        forced = pins.get(host)
        if forced is not None:
            return _orig_getaddrinfo(forced, *args, **kwargs)
        if getattr(_pin, "strict", True):
            raise socket.gaierror(socket.EAI_NONAME, "not the host that was checked")
    return _orig_getaddrinfo(host, *args, **kwargs)


# Install once (idempotent across re-imports).
if not getattr(socket.getaddrinfo, "_netsafe_wrapped", False):
    _pinning_getaddrinfo._netsafe_wrapped = True  # type: ignore[attr-defined]
    socket.getaddrinfo = _pinning_getaddrinfo  # type: ignore[assignment]


def resolve_safe_ip(host: str) -> str | None:
    """Resolve *host* once and return one IP literal that passes ``ip_is_blocked``
    (the SAME IP we then pin the connection to), or None if any answer is unsafe
    / resolution fails."""
    if not host:
        return None
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        return None if ip_is_blocked(ip_obj) else str(ip_obj)
    if host.lower() in METADATA_HOSTS:
        return None
    try:
        infos = _orig_getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return None
    picked: str | None = None
    for info in infos:
        addr_str = info[4][0]
        if "%" in addr_str:
            addr_str = addr_str.split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(addr_str)
        except ValueError:
            return None
        if ip_is_blocked(ip):
            return None
        if picked is None:
            picked = str(ip)
    return picked


def _canonical(url: str) -> tuple[str, str]:
    """Return ``(url as it will be sent, host that will be connected to)``.

    Raises ``SSRFBlocked`` if it is not an http(s) URL with a plain host.
    """
    try:
        sent = requests.Request("GET", url).prepare().url or ""
        p = parse_url(sent)
    except (requests.RequestException, ValueError) as e:
        raise SSRFBlocked("unparseable URL") from e
    if p.scheme not in ("http", "https"):
        raise SSRFBlocked(f"scheme {p.scheme!r} not allowed")
    host = (p.host or "").strip("[]")
    if not host or "%" in host:
        raise SSRFBlocked("missing or encoded host")
    if host.rstrip(".").lower() in METADATA_HOSTS:
        raise SSRFBlocked("metadata host")
    return sent, host


def _by_address(url: str, ip: str) -> tuple[str, str]:
    """*url* with its host replaced by *ip*, and the Host header it needs."""
    p = parse_url(url)
    name = p.host if p.port is None else f"{p.host}:{p.port}"
    return p._replace(host=f"[{ip}]" if ":" in ip else ip).url, name


def url_is_safe(url: str) -> bool:
    """Scheme (http/https) + host validation for one URL - a pre-flight check
    for handing a user-supplied URL to a third party (e.g. a shortener)."""
    try:
        _, host = _canonical(url)
    except SSRFBlocked:
        return False
    return resolve_safe_ip(host) is not None


# ── total deadline ────────────────────────────────────────────────────────
# A read timeout restarts with every byte, so a server that sends one byte at
# a time can hold a thread for hours.  A timer closes the socket instead, which
# ends a blocked read of the headers or the body.

class _Watch:
    def __init__(self, seconds: float) -> None:
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self.expired = False
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def connected(self, sock: socket.socket) -> None:
        with self._lock:
            self._sock = sock
            if self.expired:
                self._close()

    def _expire(self) -> None:
        with self._lock:
            self.expired = True
            self._close()

    def _close(self) -> None:
        try:
            if self._sock is not None:
                # The base method: SSLSocket's would drop the TLS state that
                # another thread is reading from.
                socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
        except OSError:
            pass   # already closed

    def cancel(self) -> None:
        self._timer.cancel()


class _Watched:
    """Connection mixin: tell this thread's watch which socket to close."""

    def connect(self) -> None:
        super().connect()   # type: ignore[misc]
        watch = getattr(_pin, "watch", None)
        if watch is not None:
            watch.connected(self.sock)   # type: ignore[attr-defined]


class _WatchedAdapter(HTTPAdapter):
    def __init__(self, tls_host: str | None = None) -> None:
        self._tls_host = tls_host
        super().__init__()

    @staticmethod
    def _use_watched(manager):
        manager.pool_classes_by_scheme = {
            "http": type("Pool", (HTTPConnectionPool,), {
                "ConnectionCls": type("Conn", (_Watched, HTTPConnection), {})}),
            "https": type("SPool", (HTTPSConnectionPool,), {
                "ConnectionCls": type("SConn", (_Watched, HTTPSConnection), {})}),
        }

    def init_poolmanager(self, *a, **k):
        super().init_poolmanager(*a, **k)
        self._use_watched(self.poolmanager)

    def proxy_manager_for(self, *a, **k):
        if self._tls_host:   # the URL has an address, the certificate a name
            k.update(server_hostname=self._tls_host, assert_hostname=self._tls_host)
        manager = super().proxy_manager_for(*a, **k)
        self._use_watched(manager)
        return manager


@contextmanager
def safe_open(method: str, url: str, ua: str, *, follow_redirects: bool = True,
              timeout: int = DEFAULT_TIMEOUT, max_redirects: int = DEFAULT_MAX_REDIRECTS,
              total: float | None = None):
    """Context manager yielding a streaming Response fetched with per-hop SSRF
    validation + DNS pinning.  Raises ``SSRFBlocked`` for an unsafe/unresolvable
    host, bad scheme, or hop-limit overrun, or ``requests.RequestException`` on
    transport error, including one raised while the caller reads the body.
    Read the body INSIDE the with-block; session closed on exit.  *total* bounds
    everything from the first connection to the end of the with-block.
    """
    session: requests.Session | None = None
    watch = _Watch(DEFAULT_TOTAL if total is None else total)
    try:
        current = url
        for _ in range(max_redirects + 1):
            current, host = _canonical(current)
            pinned = resolve_safe_ip(host)
            if watch.expired:
                raise requests.Timeout("request took too long")
            if pinned is None:
                raise SSRFBlocked("refusing non-public or unresolvable host")
            if session is not None:
                session.close()
            session = requests.Session()
            sent, headers = current, {"User-Agent": ua}
            proxies = requests.utils.get_environ_proxies(current)
            proxied = bool(requests.utils.select_proxy(current, proxies))
            if proxied:
                # A proxy looks names up itself, and could get another answer
                # than the one checked here.  So it is given the address.
                sent, headers["Host"] = _by_address(current, pinned)
            for scheme in ("http://", "https://"):
                session.mount(scheme, _WatchedAdapter(
                    host if proxied and current.startswith("https:") else None))
            # Pin this thread's DNS for the request: urllib3 will resolve `host`
            # to exactly `pinned` (the validated IP), so it cannot rebind to an
            # internal address.  Cleared right after the connection is made
            # (the body read reuses the established connection).
            # A configured proxy has to be looked up too, so the lock is off then.
            _pin.strict = not proxied
            _pin.map = {host: pinned}
            _pin.watch = watch
            try:
                resp = session.request(method, sent, headers=headers, proxies=proxies,
                                       allow_redirects=False, timeout=timeout, stream=True)
                resp.url = current
            finally:
                _pin.map = {}
                _pin.watch = None
            if resp.is_redirect or resp.is_permanent_redirect:
                if not follow_redirects:
                    yield resp
                    return
                loc = resp.headers.get("Location")
                resp.close()
                if not loc:
                    raise SSRFBlocked("redirect without Location")
                current = urljoin(current, loc)
                continue
            yield resp
            return
        raise SSRFBlocked("redirect limit exceeded")
    except (_TransportError, OSError) as e:
        if isinstance(e, requests.RequestException):
            raise
        # Reading resp.raw raises urllib3 errors, which callers do not expect.
        raise requests.ConnectionError(type(e).__name__) from e
    finally:
        watch.cancel()
        if session is not None:
            session.close()
