"""Finds and loads the local yt-dlp checkout that powers Paste Link.

The checkout is the source of truth: it is looked up (``CHRYSA_YTDLP_DIR``, then a ``yt-dlp`` folder next to the
Chrysa folder), put first on ``sys.path`` and imported, and the import is refused if ``yt_dlp`` resolves to anywhere
else (a pip install, a conda copy). Nothing here touches the network (updates are :func:`chrysa.updater.update_ytdlp`) and no ``yt-dlp`` executable is run.

yt-dlp's core needs only the standard library. What it finds in Chrysa's environment is used when present:
``certifi``/``requests`` (already installed for subliminal) and ``curl_cffi`` (browser impersonation).
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
from pathlib import Path

ENV_VAR = "CHRYSA_YTDLP_DIR"
_lock = threading.Lock()
_module = None


class EngineUnavailable(RuntimeError):
    """The local yt-dlp checkout is missing or could not be imported."""


def default_dir() -> Path:
    """Where run.sh (and the in-app updater) put yt-dlp: a ``yt-dlp`` folder next to the Chrysa folder."""
    return Path(__file__).resolve().parent.parent.parent / "yt-dlp"


def checkout_dir() -> Path | None:
    """The yt-dlp checkout to use: ``$CHRYSA_YTDLP_DIR``, else ``<Chrysa folder>/../yt-dlp``."""
    candidates = []
    if os.environ.get(ENV_VAR):
        candidates.append(Path(os.environ[ENV_VAR]).expanduser())
    candidates.append(default_dir())
    return next((p.resolve() for p in candidates if (p / "yt_dlp" / "__init__.py").is_file()), None)


def load():
    """Import and return the local ``yt_dlp`` package (thread-safe, once)."""
    global _module
    with _lock:
        if _module is not None:
            return _module
        root = checkout_dir()
        if root is None:
            raise EngineUnavailable(
                f"The download engine wasn't found. Put the yt-dlp folder next to Chrysa, or set {ENV_VAR}.")
        loaded = sys.modules.get("yt_dlp")
        if loaded is None:
            sys.path.insert(0, str(root))
        try:
            import yt_dlp  # noqa: PLC0415
        except Exception as error:
            raise EngineUnavailable(f"The download engine could not be loaded ({type(error).__name__}).") from error
        where = Path(yt_dlp.__file__).resolve().parent.parent
        if where != root:
            raise EngineUnavailable(f"yt_dlp was already loaded from {where}, not the local checkout {root}.")
        _module = yt_dlp
        return yt_dlp


def version() -> str:
    return load().version.__version__


def impersonation_available() -> bool:
    """Whether a request handler that can impersonate a browser (``curl_cffi``) is installed."""
    try:
        yt_dlp = load()
        with yt_dlp.YoutubeDL({"quiet": True, "impersonate": yt_dlp.networking.impersonate.ImpersonateTarget()}):
            return True
    except Exception:  # yt-dlp raises YoutubeDLError when no handler supports the target
        return False


# Browser fingerprints to impersonate, in order. yt-dlp's default is the newest Chrome, whose post-quantum TLS hello
# (larger than one packet) some networks' filters drop: older Chrome and Safari 18 send a classic one.
TARGETS = ("", "chrome-116", "safari-18.0", "chrome-110")
_working_target: str | None = None  # the target that last got through on this network


def impersonate_targets() -> list[str]:
    """:data:`TARGETS` with the one that last worked first (``""`` is yt-dlp's default choice)."""
    with _lock:
        good = _working_target
    return [good] + [t for t in TARGETS if t != good] if good is not None else list(TARGETS)


def target_worked(target: str) -> None:
    global _working_target
    with _lock:
        _working_target = target


def impersonate_target(name: str = ""):
    """The ``ImpersonateTarget`` for one of :data:`TARGETS`."""
    target = load().networking.impersonate.ImpersonateTarget
    return target.from_str(name) if name else target()


def _cookie_stores() -> dict[str, list[Path]]:
    home = Path.home()
    config = home / ".config"
    firefox = [home / ".mozilla/firefox", home / "snap/firefox/common/.mozilla/firefox",
               home / ".var/app/org.mozilla.firefox/.mozilla/firefox"]
    return {
        "firefox": [p for root in firefox for p in root.glob("*/cookies.sqlite")],
        "chrome": list((config / "google-chrome").glob("*/Cookies")),
        "chromium": list((config / "chromium").glob("*/Cookies")) + list((home / "snap/chromium/common/chromium").glob("*/Cookies")),
        "brave": list((config / "BraveSoftware/Brave-Browser").glob("*/Cookies")),
        "edge": list((config / "microsoft-edge").glob("*/Cookies")),
        "vivaldi": list((config / "vivaldi").glob("*/Cookies")),
        "opera": list((config / "opera").glob("Cookies")),
    }


def detect_browser() -> str:
    """The installed browser used most recently, as yt-dlp names it, or ``""`` (so sign-ins need no setting)."""
    newest, best = 0.0, ""
    for name, paths in _cookie_stores().items():
        for path in paths:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime > newest:
                newest, best = mtime, name
    return best


def js_runtime() -> str | None:
    """A JavaScript runtime other than yt-dlp's default (deno) that is installed, as yt-dlp names it."""
    if shutil.which("deno"):
        return None  # enabled by default already
    return next((name for name in ("node", "quickjs", "bun") if shutil.which(name if name != "quickjs" else "qjs")), None)
