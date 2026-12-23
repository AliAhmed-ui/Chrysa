"""An automatic route out of a blocked region: a private Tor client that Chrysa starts only when it is needed.

Used by :mod:`chrysa.linkdl` after a geo-restriction failure when the user has not set a proxy of their own, and by
:mod:`chrysa.unblock` when a search mirror's name is blocked by the local DNS (``socks5h`` resolves at the exit). Tor is
free and needs no account, so it is the one exit Chrysa can offer without inventing a third-party proxy. It must be
installed (``sudo apt install tor``); Chrysa runs its own instance on a random local port, asks for an exit in a
country the site says it serves when yt-dlp names one, and stops it when Chrysa closes. Tor is slower than a direct
connection and some sites refuse its exits, so it is a fallback, never the first attempt.

Where Tor itself is blocked (it reaches a relay and then stalls), Chrysa switches to Tor's disguised bridges with no
setting: obfs4 (``obfs4proxy``/``lyrebird``), then Snowflake (``snowflake-client``), whichever is installed. The
bridge lines are Tor Browser's built-in ones, refreshed from the Tor Project's own service when it answers and
shipped here otherwise. The way that worked is remembered on disk, so the next start goes straight to it.
"""

from __future__ import annotations

import atexit
import json
import logging
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("chrysa.geoproxy")

BOOT_SECONDS = 75  # a plain start
BRIDGE_SECONDS = 150  # a bridged start (Snowflake took 60 s on a censored network)
STALL_SECONDS = {"direct": 25, "obfs4": 60, "snowflake": 90}  # no bootstrap progress for this long = blocked

# How each transport is run: tor's ClientTransportPlugin method and the programs that provide it.
TRANSPORTS = {"obfs4": ("obfs4", ("lyrebird", "obfs4proxy")), "snowflake": ("snowflake", ("snowflake-client",))}
ORDER = ("direct", "obfs4", "snowflake")

MOAT = "https://bridges.torproject.org/moat/circumvention/builtin"  # Tor Browser's built-in bridges, as JSON
BRIDGES_MAX_AGE = 7 * 86400
STATE_FILE = Path.home() / ".cache" / "chrysa" / "tor.json"  # {"transport", "bridges", "fetched"}

# Tor Browser's built-in bridges (from MOAT, 2026-12-16), used when the service cannot be reached.
BUILTIN_BRIDGES = {
    "obfs4": [
        "obfs4 45.145.95.6:27015 C5B7CD6946FF10C5B3E89691A7D3F2C122D2117C "
        "cert=TD7PbUO0/0k6xYHMPW3vJxICfkMZNdkRrb63Zhl5j9dW3iRGiCx0A7mPhe5T2EDzQ35+Zw iat-mode=0",
        "obfs4 146.57.248.225:22 10A6CD36A537FCE513A322361547444B393989F0 "
        "cert=K1gDtDAIcUfeLqbstggjIw2rtgIKqdIhUlHp82XRqNSq/mtAjp1BIC9vHKJ2FAEpGssTPw iat-mode=0",
        "obfs4 51.222.13.177:80 5EDAC3B810E12B01F6FD8050D2FD3E277B289A08 "
        "cert=2uplIpLQ0q9+0qMFrK5pkaYRDOe460LL9WHBvatgkuRr/SL31wBOEupaMMJ6koRE6Ld0ew iat-mode=0",
        "obfs4 212.83.43.74:443 39562501228A4D5E27FCA4C0C81A01EE23AE3EE4 "
        "cert=PBwr+S8JTVZo6MPdHnkTwXJPILWADLqfMGoVvhZClMq/Urndyd42BwX9YFJHZnBB3H0XCw iat-mode=1",
    ],
    "snowflake": [
        "snowflake 192.0.2.4:80 8838024498816A039FCBBAB14E6F40A0843051FA fingerprint=8838024498816A039FCBBAB14E6F40A0843051FA "
        "url=https://1098762253.rsc.cdn77.org/ fronts=app.datapacket.com,www.datapacket.com "
        "ice=stun:stun.epygi.com:3478,stun:stun.uls.co.za:3478,stun:stun.voipgate.com:3478,stun:stun.mixvoip.com:3478,"
        "stun:stun.telnyx.com:3478,stun:stun.hot-chilli.net:3478,stun:stun.fitauto.ru:3478,stun:stun.m-online.net:3478 "
        "utls-imitate=hellorandomizedalpn",
    ],
}


class TorUnavailable(RuntimeError):
    """Tor is not installed or did not start (shown to the user without technical detail)."""


def installed() -> bool:
    return shutil.which("tor") is not None


def transport_program(name: str) -> str | None:
    """The installed program that provides *name* (obfs4 / snowflake), or None."""
    return next((path for path in map(shutil.which, TRANSPORTS[name][1]) if path), None)


def available() -> list[str]:
    """Ways to start Tor on this machine, the one that worked last first. Once a bridge was needed, the plain start
    goes last: the network blocks it, and trying it first would only add its stall time to every start."""
    ways = ["direct"] + [name for name in ORDER[1:] if transport_program(name)]
    last = _state().get("transport")
    if last not in ways:
        return ways
    rest = [w for w in ways if w not in (last, "direct")]
    return [last] + rest + ([] if last == "direct" else ["direct"])


def _state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(**changes) -> None:
    data = {**_state(), **changes}
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(data))
    except OSError as error:
        log.debug("[TOR] could not remember %s: %s", list(changes), error)


def _valid_lines(name: str, lines) -> list[str]:
    return [line for line in lines or () if isinstance(line, str) and line.startswith(name + " ") and "\n" not in line]


def bridges(name: str, fetch=None) -> list[str]:
    """Bridge lines for *name*: fresh from the Tor Project when due and reachable, else cached, else shipped."""
    state = _state()
    cached = (state.get("bridges") or {}) if isinstance(state.get("bridges"), dict) else {}
    if time.time() - float(state.get("fetched") or 0) > BRIDGES_MAX_AGE:
        try:
            fresh = (fetch or _fetch_bridges)()
        except (OSError, ValueError) as error:
            log.info("[TOR] built-in bridge list not refreshed: %s", error)
        else:
            lines = {k: _valid_lines(k, fresh.get(k)) for k in TRANSPORTS}
            if any(lines.values()):
                cached = lines
                _save_state(bridges=lines, fetched=time.time())
    return list(dict.fromkeys(_valid_lines(name, cached.get(name)) or BUILTIN_BRIDGES[name]))


def _fetch_bridges() -> dict:
    request = urllib.request.Request(MOAT, data=b"", method="POST",
                                     headers={"Content-Type": "application/vnd.api+json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("unexpected bridge list")
    return data


class _Route:
    def __init__(self, process: subprocess.Popen, port: int, data: Path) -> None:
        self.process, self.port, self.data = process, port, data

    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self) -> None:
        if self.alive():
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        shutil.rmtree(self.data, ignore_errors=True)


_lock = threading.Lock()  # guards _routes only, held briefly: running() must never wait for a start
_start_lock = threading.Lock()  # one start at a time (a bridged one can take minutes)
_routes: dict[tuple[str, ...], _Route] = {}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _countries(codes) -> tuple[str, ...]:
    return tuple(sorted(c.lower() for c in (codes or ()) if re.fullmatch(r"[A-Za-z]{2}", str(c))))


def tor_args(tor: str, port: int, data: Path, key: tuple[str, ...], way: str, lines: list[str] = ()) -> list[str]:
    """The command line for one start (no shell): plain, or through the bridges of transport *way*."""
    args = [tor, "--SocksPort", f"127.0.0.1:{port}", "--DataDirectory", str(data), "--ClientOnly", "1",
            "--Log", "notice stdout", "--ControlPort", "0", "--ClientUseIPv6", "0"]
    if key:
        args += ["--ExitNodes", ",".join("{%s}" % c for c in key), "--StrictNodes", "1"]
    if way != "direct":
        args += ["--UseBridges", "1", "--ClientTransportPlugin", f"{TRANSPORTS[way][0]} exec {transport_program(way)}"]
        for line in lines:
            args += ["--Bridge", line]
    return args


def _boot(tor: str, key: tuple[str, ...], way: str, stop: threading.Event | None) -> _Route | None:
    """Start Tor one *way*; the running route once bootstrapped, None if it stalled or failed."""
    lines = bridges(way) if way != "direct" else []
    data = Path(tempfile.mkdtemp(prefix="chrysa-tor-"))
    port = _free_port()
    process = subprocess.Popen(tor_args(tor, port, data, key, way, lines), stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)  # no shell
    route = _Route(process, port, data)
    ready = threading.Event()
    progress = {"percent": -1, "at": time.monotonic()}

    def watch() -> None:
        for line in process.stdout:  # type: ignore[union-attr]
            match = re.search(r"Bootstrapped (\d+)%", line)
            if match and int(match.group(1)) > progress["percent"]:
                progress.update(percent=int(match.group(1)), at=time.monotonic())
            if "Bootstrapped 100%" in line:
                ready.set()
    threading.Thread(target=watch, name="chrysa-tor", daemon=True).start()
    deadline = time.monotonic() + (BOOT_SECONDS if way == "direct" else BRIDGE_SECONDS)
    while not ready.is_set():
        stalled = time.monotonic() - progress["at"] > STALL_SECONDS[way]
        if not route.alive() or stalled or time.monotonic() > deadline or (stop is not None and stop.is_set()):
            log.info("[TOR] %s start %s at %d%%", way, "stalled" if stalled else "ended", max(progress["percent"], 0))
            route.stop()
            return None
        ready.wait(0.3)
    return route


def proxy_for(countries=(), stop: threading.Event | None = None) -> str:
    """A ``socks5h://127.0.0.1:port`` URL for a running private Tor, starting one if needed.

    Blocks until Tor is up: about 75 s at most plainly; on a network that blocks Tor, a few minutes at worst the first
    time while the bridges are tried (the way that worked is remembered, so later starts take well under a minute).
    """
    tor = shutil.which("tor")
    if tor is None:
        raise TorUnavailable("Tor is not installed.")
    key = _countries(countries)
    with _start_lock:
        url = running(key)
        if url:
            return url
        for way in available():
            if stop is not None and stop.is_set():
                break
            route = _boot(tor, key, way, stop)
            if route is not None:
                with _lock:
                    _routes[key] = route
                _save_state(transport=way)
                log.info("[TOR] private Tor route ready (%s, exit %s)", way, ",".join(key) or "any")
                return f"socks5h://127.0.0.1:{route.port}"
        raise TorUnavailable("Tor did not start.")


def running(countries=()) -> str:
    """The ``socks5h://`` URL of a private Tor route that is already up, or ``""`` (never starts one)."""
    with _lock:
        route = _routes.get(_countries(countries))
        return f"socks5h://127.0.0.1:{route.port}" if route is not None and route.alive() else ""


def stop_all() -> None:
    with _lock:
        routes = list(_routes.values())
        _routes.clear()
    for route in routes:
        route.stop()


atexit.register(stop_all)
