"""Veil search's second chance: yt-dlp's networking for the sources plain urllib cannot reach.

:func:`chrysa.bd.get` asks for a page with the standard library first. When that fails in a way another route can
fix, it hands the failure to the :class:`Rescue` that :func:`install` puts in ``bd.rescue``:

* an anti-bot page or refusal (Cloudflare's "Just a moment…", HTTP 403, a challenge served with 503): browser
  impersonation (yt-dlp's ``curl_cffi`` handler, which presents a real browser's TLS and HTTP/2 fingerprint and its
  own matching headers), one fingerprint after another until one gets through (:data:`chrysa.ytdlp.TARGETS`; the
  one that worked is tried first from then on, here and in Paste Link); then the same plus the cookies of the
  browser the user chose for Paste Link, or else the browser used most recently (a ``cf_clearance`` from having
  visited the mirror there); then the proxy the user configured;
* a name that does not resolve even through DNS-over-HTTPS (:mod:`chrysa.doh`, which :func:`install` turns on), or
  a connection reset (how DPI blocks look): the user's proxy, then a private Tor route over ``socks5h`` so the name
  is resolved at the exit. Tor takes up to a minute to start, longer than a search waits, so the first such failure
  starts it in the background and the next search uses it.

Rate limiting (HTTP 429), timeouts and genuine server errors are left alone: no route fixes those. What worked is
remembered per host for this session, so later pages and detail requests go straight to it. Nothing here solves an
interactive challenge (Turnstile); for those the browser-cookies route is the only one that helps. None of it needs
a setting: the user only types a search or pastes a link.
"""

from __future__ import annotations

import logging
import socket
import threading
import urllib.error
from collections.abc import Callable
from urllib.parse import urlsplit

from . import bd, doh, geoproxy, ytdlp

log = logging.getLogger("chrysa.unblock")

IMPERSONATE, COOKIES, PROXY, TOR = "impersonate", "cookies", "proxy", "tor"
STEP_TEXT = {IMPERSONATE: "browser access", COOKIES: "browser cookies", PROXY: "your proxy", TOR: "private route"}
ATTEMPT_TIMEOUT = 8.0  # a fingerprint a filter drops just hangs; do not let one eat the whole search

_RESET = ("connection reset", "reset by peer", "errno 104")


def wants_route(error: BaseException) -> str:
    """Which kind of help *error* (raised by :func:`bd.get`'s direct attempt) could use: ``"blocked"``,
    ``"unreachable"`` or ``""``."""
    status, detail = bd.classify_error(error)
    if status == bd.BLOCKED:
        return "" if "429" in detail else "blocked"
    if status == bd.OFFLINE:
        reason = getattr(error, "reason", error)
        text = str(reason).lower()
        if isinstance(reason, (socket.gaierror, ConnectionResetError)) or any(s in text for s in _RESET):
            return "unreachable"
    return ""


class Rescue:
    """The routes yt-dlp offers, tried in order for one failure; see the module docstring."""

    def __init__(self, settings: Callable[[], tuple[str, str]] = lambda: ("", ""),
                 impersonation: Callable[[], bool] = ytdlp.impersonation_available,
                 tor_installed: Callable[[], bool] = geoproxy.installed,
                 tor_running: Callable[[], str] = geoproxy.running,
                 start_tor: Callable[[], str] = geoproxy.proxy_for,
                 targets: Callable[[], list[str]] = ytdlp.impersonate_targets,
                 target_worked: Callable[[str], None] = ytdlp.target_worked,
                 detect_browser: Callable[[], str] = ytdlp.detect_browser) -> None:
        self.settings = settings  # (proxy, cookies browser): what the user set for Paste Link, both optional
        self._impersonation = impersonation
        self._targets, self._target_worked = targets, target_worked
        self._detect_browser, self._browser = detect_browser, None
        self._tor_installed, self._tor_running, self._start_tor = tor_installed, tor_running, start_tor
        self._can_impersonate: bool | None = None
        self._lock = threading.Lock()
        self._routes: dict[str, tuple[str, dict]] = {}  # host -> (step, yt-dlp parameters) that got through
        self._tor_starting = False
        self._local = threading.local()  # one YoutubeDL per thread and parameter set

    # --- what bd.get calls

    def remembers(self, url: str) -> bool:
        with self._lock:
            return _host(url) in self._routes

    def fetch_remembered(self, url: str, accept: str | None, timeout: float) -> str | None:
        with self._lock:
            step, params = self._routes.get(_host(url)) or (None, None)
        if params is None or (step == TOR and params.get("proxy") != self._tor_running()):
            self.forget(url)
            return None
        try:
            return self._open(url, accept, timeout, params)
        except Exception as error:
            log.info("[UNBLOCK] %s via %s stopped working (%s)", _host(url), step, error)
            self.forget(url)
            return None

    def fetch(self, url: str, accept: str | None, timeout: float, error: BaseException) -> str | None:
        need = wants_route(error)
        if not need:
            return None
        attempts = [(s, p) for s in self.plan(need) for p in self._attempts(s)]
        steps = list(dict.fromkeys(s for s, _ in attempts))
        if need == "unreachable" and TOR not in steps:
            self._warm_tor()
        if not attempts:
            return None
        status, detail = bd.classify_error(error)
        last = None
        for step, params in attempts:
            try:
                text = self._open(url, accept, min(timeout, ATTEMPT_TIMEOUT), params)
            except Exception as failure:
                last = failure
                log.info("[UNBLOCK] %s via %s %s failed: %s", _host(url), step, params.get("impersonate", ""), failure)
                continue
            with self._lock:
                self._routes[_host(url)] = (step, params)
            if "impersonate" in params:
                self._target_worked(params["impersonate"])
            log.info("[UNBLOCK] %s reached via %s %s after: %s", _host(url), step, params.get("impersonate", ""), detail)
            return text
        tried = ", ".join(STEP_TEXT[s] for s in steps)
        if isinstance(last, bd.SourceError) and last.status == bd.BLOCKED:
            status = bd.BLOCKED  # got further (a challenge instead of no answer); that is the more telling cause
        raise bd.SourceError(status, f"{detail} (also tried {tried})") from error

    def forget(self, url: str) -> None:
        with self._lock:
            self._routes.pop(_host(url), None)

    # --- planning

    def plan(self, need: str) -> list[str]:
        """Every step that could fix *need*, in order (steps this machine or the user cannot offer included)."""
        if need == "blocked":
            return [IMPERSONATE, COOKIES, PROXY]
        if need == "unreachable":
            return [PROXY, TOR]
        return []

    def impersonation(self) -> bool:
        if self._can_impersonate is None:
            self._can_impersonate = bool(self._impersonation())
        return self._can_impersonate

    def browser(self) -> str:
        """The browser whose cookies to use: the user's Paste Link choice, else the one used most recently."""
        chosen = self.settings()[1]
        if chosen:
            return chosen
        if self._browser is None:
            self._browser = self._detect_browser() or ""
        return self._browser

    def _attempts(self, step: str) -> list[dict]:
        """The yt-dlp parameter sets to try for *step* ([] when it cannot be offered right now).

        Browser access tries every fingerprint; the routes after it use the best one known (filters that drop a
        fingerprint drop it for every host, and the first that worked is first in the list by then)."""
        proxy = self.settings()[0]
        targets = self._targets() if self.impersonation() else []
        best = {"impersonate": targets[0]} if targets else {}
        if step == IMPERSONATE:
            return [{"impersonate": t} for t in targets]
        if step == COOKIES:
            browser = self.browser()
            return [{**best, "cookiesfrombrowser": (browser,)}] if browser else []
        if step == PROXY:
            return [{**best, "proxy": proxy}] if proxy else []
        if step == TOR:
            route = self._tor_running()
            return [{**best, "proxy": route}] if route else []
        raise KeyError(step)

    def _warm_tor(self) -> None:
        """Start the private route in the background (a search does not wait the minute it can take)."""
        with self._lock:
            if self._tor_starting or not self._tor_installed():
                return
            self._tor_starting = True

        def start() -> None:
            try:
                self._start_tor()
                log.info("[UNBLOCK] private route ready for blocked mirrors")
            except Exception as error:
                log.info("[UNBLOCK] private route did not start: %s", error)
            finally:
                with self._lock:
                    self._tor_starting = False
        threading.Thread(target=start, name="chrysa-unblock-tor", daemon=True).start()

    # --- yt-dlp

    def _ydl(self, params: dict):
        yt_dlp = ytdlp.load()
        cache = self._local.__dict__.setdefault("ydl", {})
        key = tuple(sorted((k, repr(v)) for k, v in params.items()))
        ydl = cache.get(key)
        if ydl is None:
            options = {"quiet": True, "no_warnings": True, "noprogress": True, "logger": _Quiet()}
            if "impersonate" in params:
                options["impersonate"] = ytdlp.impersonate_target(params["impersonate"])
            if params.get("cookiesfrombrowser"):
                options["cookiesfrombrowser"] = params["cookiesfrombrowser"]
            if params.get("proxy"):
                options["proxy"] = params["proxy"]
            ydl = cache[key] = yt_dlp.YoutubeDL(options)
        return ydl

    def _open(self, url: str, accept: str | None, timeout: float, params: dict) -> str:
        """GET *url* with yt-dlp; failures are raised as :class:`bd.SourceError` (or what bd already classifies)."""
        yt_dlp = ytdlp.load()
        errors = yt_dlp.networking.exceptions
        # With impersonation the handler supplies a User-Agent that matches the fingerprint; sending our own would not.
        request = yt_dlp.networking.Request(url, headers={"Accept": accept} if accept else {},
                                            extensions={"timeout": timeout})
        try:
            with self._ydl(params).urlopen(request) as response:
                text = response.read().decode("utf-8", "replace")
                bd._local.final_url = response.url
        except errors.HTTPError as error:
            body = ""
            try:
                body = error.response.read().decode("utf-8", "replace")
            except Exception:
                pass
            if error.status in (403, 503) and bd.is_challenge(body):
                raise bd.SourceError(bd.BLOCKED, f"anti-bot challenge page (HTTP {error.status})") from error
            raise urllib.error.HTTPError(url, error.status, str(error), {}, None) from error
        except errors.TransportError as error:
            low = str(error).lower()
            if "resolve" in low:
                raise bd.SourceError(bd.OFFLINE, "name lookup failed") from error
            if "timed out" in low or "timeout" in low:
                raise bd.SourceError(bd.TIMEOUT, "no answer in time") from error
            raise bd.SourceError(bd.OFFLINE, str(error)[:120]) from error
        except errors.RequestError as error:
            raise bd.SourceError(bd.OFFLINE, str(error)[:120]) from error
        if bd.is_challenge(text):
            raise bd.SourceError(bd.BLOCKED, "anti-bot challenge page")
        return text


class _Quiet:
    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        log.debug("[UNBLOCK] yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        log.debug("[UNBLOCK] yt-dlp: %s", msg)


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


def install(settings: Callable[[], tuple[str, str]] = lambda: ("", "")) -> Rescue:
    """Give Veil search its second chance and turn on DNS-over-HTTPS for blocked names (search and Paste Link);
    *settings* returns the optional Paste Link ``(proxy, cookies browser)``."""
    doh.install()
    bd.rescue = Rescue(settings)
    return bd.rescue


def uninstall() -> None:
    bd.rescue = None
    doh.uninstall()
