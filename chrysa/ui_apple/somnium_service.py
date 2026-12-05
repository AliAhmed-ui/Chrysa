"""Somnium for the window: the engine wrapped in Qt signals, the Library fed into its queue, settings kept.

Nothing here can stop Chrysa or Veil from working: a database that will not open, a missing worker or an
engine that dies all end in a :class:`Status` that the SOMNIUM destination explains, and every call from
the window is a non-blocking hand-over to the engine thread.
"""

from __future__ import annotations

import logging
import os

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from ..library import Library
from ..models import Media
from ..somnium import ENABLED_SETTING, MODE_SETTING, MODES, SPOILER_SETTING, native
from ..somnium.engine import Engine, Status
from ..somnium.store import Frame, MediaRef, SomniumStore, StudiedTitle
from .services import _SignalHandler

log = logging.getLogger("chrysa.somnium")

NO_ENGINE_ENV = "CHRYSA_SOMNIUM_NO_ENGINE"  # tests: keep the destination, never start analysis

SPOILER_SHARE = 0.35  # with spoiler protection, frames of an unfinished title come from its first 35 % ...
# ... or from before where the viewer stopped, whichever is further in.


class _BuildWorker(QThread):
    finishedBuild = pyqtSignal(bool, str)
    logLine = pyqtSignal(str, str)

    def run(self) -> None:
        ok, message = native.build(lambda line: self.logLine.emit("INFO", f"Somnium build: {line}"),
                                   self.isInterruptionRequested)
        self.finishedBuild.emit(ok, message)


class SomniumService(QObject):
    statusChanged = pyqtSignal(object)  # Status
    framesChanged = pyqtSignal(int)     # media id with new frames, or -1 for "anything may have changed"
    logLine = pyqtSignal(str, str)      # level, message (for the Activity log)
    buildFinished = pyqtSignal(bool, str)

    def __init__(self, library: Library, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.library = library
        self.store: SomniumStore | None = None
        self.engine: Engine | None = None
        self.error = ""
        self._closed = False
        self._builder: _BuildWorker | None = None
        try:
            self.store = SomniumStore(library.paths.data_dir / "somnium.db", library.paths.data_dir / "somnium" / "frames")
        except Exception as error:  # a damaged or newer database: Somnium sits out, everything else goes on
            self.error = f"Somnium's database could not be opened ({error})."
            log.warning("[SOMNIUM] %s", self.error)
        self._handler = _SignalHandler(self.logLine.emit)
        log.addHandler(self._handler)

    # ------------------------------------------------------------ settings

    @property
    def enabled(self) -> bool:
        return self.library.flag(ENABLED_SETTING, True)

    @property
    def mode(self) -> str:
        mode = self.library.setting(MODE_SETTING) or "automatic"
        return mode if mode in MODES else "automatic"

    @property
    def spoiler_protection(self) -> bool:
        return self.library.flag(SPOILER_SETTING, True)

    def set_enabled(self, enabled: bool) -> None:
        self.library.set_flag(ENABLED_SETTING, enabled)
        if self.engine is not None:
            self.engine.set_enabled(enabled)
        elif enabled:
            self.start()
        self.statusChanged.emit(self.status())

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            return
        self.library.set_setting(MODE_SETTING, mode)
        if self.engine is not None:
            self.engine.set_mode(mode)

    def set_spoiler_protection(self, on: bool) -> None:
        self.library.set_flag(SPOILER_SETTING, on)
        self.framesChanged.emit(-1)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the engine (after the window is up: nothing here may delay Chrysa's start)."""
        if self._closed or self.engine is not None or self.store is None or os.environ.get(NO_ENGINE_ENV):
            return
        self.engine = Engine(self.store, self._command, self._on_event)
        self.engine.start(enabled=self.enabled, mode=self.mode)
        self.sync()

    def shutdown(self) -> None:
        self._closed = True  # the window is going: a start still scheduled must not happen
        if self._builder is not None:
            self._builder.requestInterruption()
            self._builder.wait(3000)
        if self.engine is not None:
            self.engine.stop()
            self.engine = None
        log.removeHandler(self._handler)

    @staticmethod
    def _command() -> list[str] | None:
        path = native.worker_path()
        return [str(path), "--nice", "10"] if path else None

    def _on_event(self, kind: str, payload: object) -> None:  # engine thread; signals hop to the UI thread
        if kind == "status":
            self.statusChanged.emit(payload)
        elif kind == "frames":
            self.framesChanged.emit(-1 if payload is None else int(payload))

    # ------------------------------------------------------------ the window tells us

    def sync(self) -> None:
        """Hand the current Library to the queue (after every scan, and so after every Veil admission)."""
        if self.engine is None or self.store is None:
            return
        first = self.store.counts()["total"] == 0
        self.engine.sync(self._refs(first))

    def _refs(self, first: bool) -> list[MediaRef]:
        library = self.library
        media: list[Media] = library.movies() + library.others()
        for show in library.shows():
            media.extend(library.episodes(show.id))
        refs = []
        for item in media:
            if first:  # the first look at an existing Library: what is being watched goes first
                priority = 5 if item.last_watched else (-5 if item.kind == "other" else 0)
            else:  # anything new from now on arrived recently (a scan or a Veil download): ahead of the backlog
                priority = 10
            refs.append(MediaRef(item.id, item.path, item.size, item.mtime, item.kind, _title(item), priority))
        return refs

    def set_playing(self, playing: bool) -> None:
        if self.engine is not None:
            self.engine.set_playing(playing)

    def reanalyse(self, media_id: int | None = None) -> None:
        if self.engine is not None:
            self.engine.reanalyse(media_id)
        elif self.store is not None:
            self.store.request_reanalysis(media_id)

    def clear_cache(self) -> None:
        if self.engine is not None:
            self.engine.clear_cache()
        elif self.store is not None:
            self.store.clear_cache()
            self.framesChanged.emit(-1)

    def build_worker(self) -> bool:
        """Build the native worker in the background; False if a build is already running."""
        if self._builder is not None:
            return False
        builder = self._builder = _BuildWorker(self)
        builder.logLine.connect(self.logLine)
        builder.finishedBuild.connect(self._built)
        builder.start()
        return True

    @property
    def building(self) -> bool:
        return self._builder is not None

    def _built(self, ok: bool, message: str) -> None:
        builder, self._builder = self._builder, None
        if builder is not None:
            builder.wait(1000)
            builder.deleteLater()
        self.logLine.emit("DONE" if ok else "WARN", f"Somnium: {message.splitlines()[0] if message else ''}")
        if ok:
            if self.engine is not None:
                self.engine.retry_worker()
            else:
                self.start()
        self.buildFinished.emit(ok, message)
        self.statusChanged.emit(self.status())

    # ------------------------------------------------------------ reading

    def status(self) -> Status:
        if self.engine is not None:
            return self.engine.status()
        counts = self.store.counts() if self.store is not None else {}
        if self.store is None:
            state, reason = "unavailable", self.error
        elif not self.enabled:
            state, reason = "off", "Somnium is off"
        elif native.worker_path() is None:
            state, reason = "unavailable", "The analysis engine is not installed"
        else:
            state, reason = "idle", ""
        return Status(enabled=self.enabled, mode=self.mode, state=state, reason=reason, counts=counts)

    def studied(self, limit: int = 60) -> list[StudiedTitle]:
        return self.store.studied(limit) if self.store is not None else []

    def frames_for(self, media_id: int) -> list[Frame]:
        return self.store.frames_for(media_id) if self.store is not None else []

    def best_frames(self, limit: int = 200) -> list[Frame]:
        return self.store.best_frames(limit) if self.store is not None else []

    def summary(self, media_id: int) -> dict:
        """How the frames of an item were chosen: {"candidates": n, "usable": n, ...} (empty if unknown)."""
        if self.store is None:
            return {}
        import json

        row = self.store.connection().execute(
            "SELECT s.summary FROM stages s JOIN items i ON i.asset_id = s.asset_id"
            " WHERE i.media_id = ? AND s.stage = 'frames' AND s.state = 'done'", (media_id,),
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else {}

    def visible_until(self, media: Media | None) -> float | None:
        """With spoiler protection, how far into ``media`` frames may come from (None = anywhere)."""
        if media is None or not self.spoiler_protection or media.is_finished:
            return None
        return max(media.total_duration * SPOILER_SHARE, media.position)


def _title(media: Media) -> str:
    if media.is_episode:
        return "  ·  ".join(p for p in (media.show_title or "", media.episode_code, media.title) if p)
    return media.title
