"""DNS-over-HTTPS for the names the system's resolver will not answer (how most ISP blocks start).

:func:`install` wraps :func:`socket.getaddrinfo`: every lookup still goes to the system first, and only one that fails
is asked of public DoH resolvers, reached by IP address so their own names need no lookup. A name found that way is
remembered (for its TTL) and handed to libcurl as a ``RESOLVE`` pin, because ``curl_cffi`` (yt-dlp's browser
impersonation) resolves names itself instead of calling Python. So urllib (Veil search), yt-dlp's own handlers and
curl all reach a DNS-blocked host without any setting.

Only names that already failed locally are sent to the resolvers, and a name that does not exist anywhere
(NXDOMAIN) still fails, just as before. A block that goes beyond DNS (a reset after the TLS hello) is not fixed
here; :mod:`chrysa.unblock` takes those.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("chrysa.doh")

# JSON DoH endpoints by address: Cloudflare, Google, Quad9.
RESOLVERS = ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve", "https://9.9.9.9:5053/dns-query")
TIMEOUT = 5.0
MIN_TTL, MAX_TTL, MISS_TTL = 60, 3600, 60

_real_getaddrinfo = socket.getaddrinfo
_lock = threading.Lock()
_cache: dict[str, tuple[float, list[str]]] = {}  # host -> (expiry, IPv4 addresses; [] = not found)
_pinned: dict[str, list[str]] = {}  # hosts the system could not resolve but DoH could
_system_ok: set[str] = set()  # hosts the system resolved (curl needs no pin for them)
_curl_request = None  # curl_cffi's original Session.request while installed


def lookup(host: str, fetch=None) -> list[str]:
    """IPv4 addresses of *host* from the first DoH resolver that answers ([] when none knows it)."""
    host = host.lower().rstrip(".")
    now = time.monotonic()
    with _lock:
        hit = _cache.get(host)
    if hit and hit[0] > now:
        return hit[1]
    fetch = fetch or _query
    found, ttl = [], MISS_TTL
    for resolver in RESOLVERS:
        try:
            answer = fetch(resolver, host)
        except (OSError, ValueError) as error:
            log.debug("[DOH] %s did not answer for %s: %s", resolver, host, error)
            continue
        records = [a for a in answer.get("Answer") or [] if a.get("type") == 1 and _is_ipv4(a.get("data", ""))]
        found = [a["data"] for a in records]
        if found:
            ttl = max(MIN_TTL, min(MAX_TTL, min(int(a.get("TTL") or MIN_TTL) for a in records)))
        break  # an answer (even "no such name") from one resolver is enough
    with _lock:
        _cache[host] = (now + ttl, found)
    return found


def _query(resolver: str, host: str) -> dict:
    url = f"{resolver}?{urllib.parse.urlencode({'name': host, 'type': 'A'})}"
    request = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _is_ipv4(text: str) -> bool:
    try:
        return ipaddress.ip_address(text).version == 4
    except ValueError:
        return False


def _is_name(host) -> bool:
    """A public DNS name worth asking DoH about (not an address, not localhost, not a bare word)."""
    if not isinstance(host, str) or "." not in host or host.endswith((".local", ".localhost", ".lan", ".internal")):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    """:func:`socket.getaddrinfo`, falling back to DoH for a public name the system cannot resolve."""
    try:
        result = _real_getaddrinfo(host, port, family, type, proto, flags)
    except socket.gaierror:
        if not _is_name(host) or family not in (0, socket.AF_INET):
            raise
        found = lookup(host)
        if not found:
            raise
        key = host.lower().rstrip(".")
        with _lock:
            first = key not in _pinned
            _pinned[key] = found
        if first:
            log.info("[DOH] %s is blocked by the local resolver; using %s", key, found[0])
        return [info for ip in found for info in _real_getaddrinfo(ip, port, socket.AF_INET, type, proto, flags)]
    if _is_name(host):
        with _lock:
            _system_ok.add(host.lower().rstrip("."))
    return result


def pinned(host: str) -> list[str]:
    """DoH addresses for *host* if the system could not resolve it, else [] (asks the system once)."""
    key = (host or "").lower().rstrip(".")
    if not _is_name(key):
        return []
    with _lock:
        if key in _pinned:
            return _pinned[key]
        if key in _system_ok:
            return []
    try:
        getaddrinfo(key, 443, 0, socket.SOCK_STREAM)
    except OSError:
        return []
    with _lock:
        return _pinned.get(key, [])


def _wrap_curl() -> None:
    """Pin DoH answers into every curl_cffi request (libcurl does its own lookups and never calls Python's)."""
    global _curl_request
    try:
        from curl_cffi import requests as curl_requests  # noqa: PLC0415
        from curl_cffi.const import CurlOpt  # noqa: PLC0415
    except ImportError:
        return
    if _curl_request is not None:
        return
    original = _curl_request = curl_requests.Session.request

    def request(self, method, url, *args, **kwargs):
        parts = urllib.parse.urlsplit(url)
        found = pinned(parts.hostname or "")
        if found:
            port = parts.port or (443 if parts.scheme == "https" else 80)
            self.curl.setopt(CurlOpt.RESOLVE, [f"{parts.hostname}:{port}:{found[0]}"])
        return original(self, method, url, *args, **kwargs)

    curl_requests.Session.request = request


def install() -> None:
    """Route failed lookups through DoH for the whole process (idempotent)."""
    socket.getaddrinfo = getaddrinfo
    _wrap_curl()


def uninstall() -> None:
    global _curl_request
    socket.getaddrinfo = _real_getaddrinfo
    if _curl_request is not None:
        from curl_cffi import requests as curl_requests  # noqa: PLC0415
        curl_requests.Session.request = _curl_request
        _curl_request = None
    with _lock:
        _cache.clear()
        _pinned.clear()
        _system_ok.clear()
