"""Somnium for the window: the engine wrapped in Qt signals, the Library fed into its queue, settings kept.

Nothing here can stop Chrysa or Veil from working: a database that will not open, a missing worker or an
engine that dies all end in a :class:`Status` that the SOMNIUM destination explains, and every call from
the window is a non-blocking hand-over to the engine thread.
"""

from __future__ import annotations

import logging
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from ..library import Library
from ..models import Media
from ..somnium import cinema, clip, curator, dialogue, playback, previews, scenes, semantic, skip_segments, transcription
from ..somnium import ENABLED_SETTING, MODE_SETTING, MODES, SPOILER_SETTING, models, native
from ..somnium.engine import Engine, Status
from ..somnium.model_runtime import Cancelled
from ..somnium.store import DialogueHit, Frame, MediaRef, SomniumStore, StudiedTitle, TimelineFrame
from ..subtitles import ExternalSubtitle
from .services import _SignalHandler

log = logging.getLogger("chrysa.somnium")

LEAD_IN_SETTING = "somnium_dialogue_lead_in"
RESOURCE_SETTINGS = {
    "somnium.cache_mib": (256, 64 * 1024, 4096),
    "somnium.idle_minutes": (0, 60, 0),
    "somnium.cpu_percent": (0, 100, 0),
}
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
    modelChanged = pyqtSignal(str)
    sceneSearchFinished = pyqtSignal(object, object, str)
    profilesChanged = pyqtSignal()
    _sceneResult = pyqtSignal(object, object, str)

    def __init__(self, library: Library, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.library = library
        self.store: SomniumStore | None = None
        self.engine: Engine | None = None
        self.error = ""
        self._closed = False
        self._builder: _BuildWorker | None = None
        self.model_path = models.directory(library.paths.data_dir, "clip")
        self.whisper_path = models.directory(library.paths.data_dir, "whisper")
        self._installing_model: str | None = None
        self._install_cancel: threading.Event | None = None
        self._query_cancel: threading.Event | None = None
        self._sceneResult.connect(self._finish_scene_search)
        self.playing = False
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
        if not enabled:
            self.cancel_scene_search()
        if self.engine is not None:
            self.engine.set_enabled(enabled)
        elif enabled:
            self.start()
        self.statusChanged.emit(self.status())
        self.profilesChanged.emit()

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
        self._configure_resources()
        self.sync()

    def resource_value(self, key: str) -> int:
        minimum, maximum, default = RESOURCE_SETTINGS[key]
        try:
            return max(minimum, min(maximum, int(self.library.setting(key, str(default)))))
        except (TypeError, ValueError):
            return default

    def set_resource(self, key: str, value: int) -> None:
        self.library.set_setting(key, value)
        self._configure_resources()

    def _configure_resources(self) -> None:
        if self.engine is not None:
            self.engine.configure_resources(self.resource_value("somnium.cache_mib") << 20,
                                            self.resource_value("somnium.idle_minutes") * 60,
                                            self.resource_value("somnium.cpu_percent") / 100)

    def shutdown(self) -> None:
        self._closed = True  # the window is going: a start still scheduled must not happen
        self.cancel_scene_search()
        self.cancel_model_install()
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
        elif kind in ("frames", "shots", "timeline", "dialogue", "transcription"):
            self.framesChanged.emit(-1 if payload is None else int(payload))
        elif kind == cinema.STAGE:
            self.profilesChanged.emit()

    @property
    def clip_installed(self) -> bool:
        return clip.ready(self.model_path)

    @property
    def whisper_installed(self) -> bool:
        return transcription.ready(self.whisper_path)

    @property
    def installing_model(self) -> str | None:
        return self._installing_model

    def install_model(self, model: str) -> None:
        if self._install_cancel is not None:
            return
        package, path, label = ((clip, self.model_path, "CLIP") if model == "clip"
                                else (transcription, self.whisper_path, "Whisper"))
        self._installing_model = model
        cancel = self._install_cancel = threading.Event()

        def run() -> None:
            try:
                package.install(path, cancel, self.modelChanged.emit)
                message = f"{label} installed."
            except Cancelled:
                message = f"{label} installation cancelled."
            except Exception as error:
                message = f"{label} installation failed: {error}"
            finally:
                self._installing_model = None
                self._install_cancel = None
            if not self._closed:
                self.modelChanged.emit(message)

        threading.Thread(target=run, name="somnium-model-install", daemon=True).start()

    def cancel_model_install(self) -> None:
        if self._install_cancel is not None:
            self._install_cancel.set()

    def remove_model(self, model: str) -> None:
        try:
            if model == "clip":
                self.cancel_scene_search()
                clip.remove(self.model_path)
                self.modelChanged.emit("CLIP removed.")
            else:
                transcription.remove(self.whisper_path)
                self.modelChanged.emit("Whisper removed.")
        except OSError as error:
            self.modelChanged.emit(f"Could not remove the model: {error}")

    def request_transcription(self, media_id: int) -> str:
        if not self.enabled or self.engine is None or self.store is None:
            return "Enable Somnium and start its analysis engine to generate subtitles."
        if not self.whisper_installed:
            return "Install Whisper in Somnium Settings to generate local subtitles."
        item = self.store.item(media_id)
        if item is None or item.asset_id is None or item.state == "stale":
            return "Somnium needs to read this video's properties before it can transcribe it."
        if any(row["cue_count"] for row in self.store.tracks_for(item.asset_id) if row["kind"] != "generated"):
            return "This title already has indexed text subtitles."
        self.engine.request_transcription(media_id)
        return "Transcription queued. It will run when background analysis is allowed."

    def cancel_transcription(self, media_id: int) -> None:
        if self.engine is not None:
            self.engine.cancel_transcription(media_id)

    def generated_subtitle(self, media_id: int) -> ExternalSubtitle | None:
        if self.store is None or not self.enabled:
            return None
        try:
            row = self.store.generated_subtitles(media_id)
        except sqlite3.Error:
            return None
        if row and Path(row["ref"]).is_file():
            language = f" · {row['language']}" if row["language"] else ""
            return ExternalSubtitle(row["ref"], row["label"] + language, False)
        return None

    def search_scenes(self, text: str, kind: str, watched: bool | None, title: str) -> object:
        self.cancel_scene_search()
        cancel = self._query_cancel = threading.Event()
        if self.engine is not None:
            self.engine.set_searching(True)

        def run() -> None:
            store = self.store
            error = ""
            matches = []
            try:
                if store is None or not self.clip_installed:
                    raise RuntimeError("Install the local CLIP model in Somnium Settings to search scenes.")
                season = re.search(r"\bseason\s+(\d+)\b", title, re.IGNORECASE)
                year = re.search(r"\byear\s+(\d{4})\b", title, re.IGNORECASE)
                title_words = re.sub(r"\b(?:season|year)\s+\d+\b", "", title, flags=re.IGNORECASE).casefold().split()
                eligible: dict[int, tuple[Media, float | None] | None] = {}

                def visible(media_id: int, time: float) -> bool:
                    if media_id not in eligible:
                        media = self.library.media(media_id)
                        if (media is None or (kind and media.kind != kind)
                                or (watched is not None and media.is_finished != watched)
                                or (season and media.season != int(season[1]))
                                or (year and media.year != int(year[1]))
                                or not all(word in media.full_title.casefold() for word in title_words)):
                            eligible[media_id] = None
                        else:
                            eligible[media_id] = media, self.visible_until(media)
                    info = eligible[media_id]
                    return info is not None and (info[1] is None or time <= info[1])

                matches = [(hit, eligible[hit.media_id][0])
                           for hit in semantic.search(store, self.model_path, text, cancel, visible)]
            except Cancelled:
                return
            except Exception as exc:
                error = str(exc)
            finally:
                if store is not None:
                    store.close()
                self.library.db.close()
            if not cancel.is_set() and not self._closed:
                self._sceneResult.emit(cancel, matches, error)

        threading.Thread(target=run, name="somnium-scene-search", daemon=True).start()
        return cancel

    def _finish_scene_search(self, request, matches: list, error: str) -> None:
        if request is not self._query_cancel:
            return
        self._query_cancel = None
        if self.engine is not None:
            self.engine.set_searching(False)
        self.sceneSearchFinished.emit(request, matches, error)

    def cancel_scene_search(self) -> None:
        cancel, self._query_cancel = self._query_cancel, None
        if cancel is not None:
            cancel.set()
            if self.engine is not None:
                self.engine.set_searching(False)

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
        self.playing = playing
        if self.engine is not None:
            self.engine.set_playing(playing)

    # ------------------------------------------------------------ poster studio

    def poster_hints(self, media_id: int):
        """What Somnium already knows about a title, for Poster Studio (every part may be empty)."""
        import numpy as np

        from ..somnium import clip, poster_studio

        hints = poster_studio.Hints()
        if self.store is None:
            return hints
        try:
            hints.shots = self.store.shots_for(media_id)
            hints.timeline = [f for f in self.store.timeline_for(media_id) if os.path.isfile(f.path)]
            hints.frames = [f for f in self.store.frames_for(media_id) if os.path.isfile(f.path)]
            hints.embeddings = [(t, np.frombuffer(v, "<f2").astype(np.float32))
                                for t, v in self.store.embeddings_for(media_id, clip.VERSION)
                                if len(v) == clip.DIMENSIONS * 2]
            item = self.store.item(media_id)
            if item is not None and item.asset_id is not None:
                summary = self.store.stage_summary(item.asset_id, cinema.STAGE)
                hints.profile = {} if "error" in summary else summary
        except Exception as error:  # a damaged index only costs the hints, never the posters
            log.warning("[SOMNIUM] Poster hints unavailable: %s", error)
        if self.clip_installed:
            hints.judge = poster_studio.SemanticJudge(self.model_path,
                                                      self.library.paths.data_dir / "somnium" / "poster-scratch")
        return hints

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

    def profile(self, media_id: int) -> dict:
        if self.store is None or not self.enabled:
            return {}
        item = self.store.item(media_id)
        if item is None or item.asset_id is None or item.state == "stale":
            return {}
        summary = self.store.stage_summary(item.asset_id, cinema.STAGE)
        return {} if "error" in summary else summary

    def atmosphere(self, media_id: int, profile: dict) -> list[str]:
        setting = self.library.setting(f"somnium.atmosphere.{media_id}")
        if setting is not None:
            try:
                return [tag for tag in json.loads(setting) if tag in cinema.ATMOSPHERES]
            except (TypeError, ValueError):
                pass
        return cinema.atmosphere(profile)

    def set_atmosphere(self, media_id: int, tags: list[str]) -> None:
        self.library.set_setting(f"somnium.atmosphere.{media_id}", json.dumps(tags))
        self.profilesChanged.emit()

    @property
    def curator_enabled(self) -> bool:
        return self.enabled and self.library.flag(curator.ENABLED, True)

    def set_curator_enabled(self, enabled: bool) -> None:
        self.library.set_flag(curator.ENABLED, enabled)
        self.profilesChanged.emit()

    def set_feedback(self, media_id: int, vote: int) -> None:
        if self.store is not None:
            self.store.set_feedback(media_id, vote)
            self.profilesChanged.emit()

    def clear_preferences(self) -> None:
        if self.store is not None:
            self.store.clear_preferences()
            self.library.set_setting(curator.SINCE, time.time())
            self.profilesChanged.emit()

    def record_viewing(self, media_id: int, started: float, seconds: float) -> None:
        if self.curator_enabled and self.store is not None:
            self.store.save_session(media_id, started, seconds)
            self.profilesChanged.emit()

    def curated(self, collection: str, movies: list[Media] | None = None) -> list[tuple[Media, str]]:
        if self.store is None or not self.curator_enabled:
            return []
        try:
            cutoff = float(self.library.setting(curator.SINCE, "0"))
        except (TypeError, ValueError):
            cutoff = 0.0
        titles = self.library.movies() if movies is None else movies
        profiles = self.store.profiles(cinema.STAGE, cinema.VERSION)
        return curator.recommend(titles, profiles, self.store.curator_feedback(), self.store.curator_sessions(cutoff),
                                 collection, time.time(), cutoff, self.atmosphere)

    def atmosphere_shelf(self, movies: list[Media]) -> tuple[str, list[Media]]:
        if self.store is None or not self.enabled:
            return "", []
        profiles = self.store.profiles(cinema.STAGE, cinema.VERSION)
        shelves: dict[str, list[Media]] = {}
        for media in movies:
            for tag in self.atmosphere(media.id, profiles.get(media.id, {})):
                shelves.setdefault(tag, []).append(media)
        if not shelves:
            return "", []
        label, titles = max(shelves.items(), key=lambda item: (sum(not m.is_finished for m in item[1]), len(item[1])))
        return (label, sorted(titles, key=lambda media: media.is_finished)[:8]) if len(titles) > 1 else ("", [])

    def find_similar(self, media_id: int, limit: int = 6) -> list[tuple[Media, list[str]]]:
        if self.store is None or not self.enabled:
            return []
        profiles = self.store.profiles(cinema.STAGE, cinema.VERSION)
        source = profiles.get(media_id)
        if not source:
            return []
        vectors = self.store.profiles("vision", clip.VERSION)
        feedback = self.store.curator_feedback() if self.curator_enabled else {}
        source_vector = vectors.get(media_id, {}).get("centroid")
        tags = set(self.atmosphere(media_id, source))
        ranked = []
        for candidate, profile in profiles.items():
            if candidate == media_id or not profile or "error" in profile or feedback.get(candidate, 0) < 0:
                continue
            vector = vectors.get(candidate, {}).get("centroid")
            visual = sum(a * b for a, b in zip(source_vector, vector, strict=True)) if source_vector and vector else None
            shared = tags.intersection(self.atmosphere(candidate, profile))
            score, reasons = cinema.similarity(source, profile, shared, visual)
            if reasons and score >= 0.65:
                if feedback.get(candidate) == 1:
                    score += 0.025
                ranked.append((score, candidate, reasons))
        ranked.sort(reverse=True)
        results, seen_shows = [], set()
        source_media = self.library.media(media_id)
        if source_media and source_media.show_id is not None:
            seen_shows.add(source_media.show_id)
        for _score, candidate, reasons in ranked:
            media = self.library.media(candidate)
            if media is None or not media.exists or (media.show_id is not None and media.show_id in seen_shows):
                continue
            results.append((media, reasons))
            if media.show_id is not None:
                seen_shows.add(media.show_id)
            if len(results) == limit:
                break
        return results

    def timeline_for(self, media_id: int) -> list[TimelineFrame]:
        try:
            return self.store.timeline_for(media_id) if self.store is not None and self.enabled else []
        except sqlite3.Error:
            log.warning("[SOMNIUM] could not load timeline thumbnails", exc_info=True)
            return []

    def chapters(self, media: Media) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
        if self.store is None:
            return [], []
        item = self.store.item(media.id)
        if item is None or item.asset_id is None or item.state == "stale":
            return [], []
        metadata = self.store.asset_probe(item.asset_id) or {}
        original = [(chapter.get("title") or f"Chapter {index}", float(chapter["start"]))
                    for index, chapter in enumerate(metadata.get("chapters", []), 1)]
        starts = playback.generated_chapters(self.store.shots_for(media.id), media.total_duration) if self.enabled else []
        return original, [(f"Chapter {index}", time) for index, time in enumerate(starts, 1)]

    def audio_gain(self, media_id: int) -> float:
        if self.store is None or not self.enabled:
            return 1.0
        item = self.store.item(media_id)
        if item is not None and item.asset_id is not None and item.state != "stale":
            audio = self.store.stage_summary(item.asset_id, "audio")
            if "integrated_lufs" in audio and "true_peak_db" in audio:
                return playback.gain_for_loudness(audio["integrated_lufs"], audio["true_peak_db"])
        return 1.0

    def skip_ranges(self, media: Media) -> tuple[tuple[float, float] | None, list[tuple[float, float | None]]]:
        if self.store is None or not self.enabled:
            return None, []
        item = self.store.item(media.id)
        chapters = []
        cues = []
        shots = []
        if item is not None and item.asset_id is not None and item.state != "stale":
            chapters = (self.store.asset_probe(item.asset_id) or {}).get("chapters", [])
            cues = self.store.excerpts_for(media.id)
            shots = self.store.shots_for(media.id)
        credits = skip_segments.credits(chapters, media.total_duration)
        if not credits and (detected := skip_segments.credit_card(cues, shots, media.total_duration)) is not None:
            credits.append(detected)
        if not media.is_episode or media.show_id is None:
            return None, credits
        setting = self.library.setting(f"somnium.recap.{media.id}")
        if setting:
            try:
                start, end = json.loads(setting)
                if 0 <= start < end <= media.total_duration:
                    return (start, end), credits
            except (TypeError, ValueError):
                pass
        if item is None or item.asset_id is None:
            return None, credits
        episode = media.episode
        previous = next((m for m in self.library.episodes(media.show_id, media.season)
                         if episode is not None and m.episode == episode - 1), None)
        if previous is None:
            return None, credits
        return skip_segments.recap(cues, shots, self.store.shots_for(previous.id),
                                   self.library.intro_for(media)), credits

    @property
    def previews_enabled(self) -> bool:
        return self.enabled and self.library.flag(previews.ENABLED, True)

    def preview_args(self, media: Media) -> tuple | None:
        if self.store is None or not self.previews_enabled:
            return None
        item = self.store.item(media.id)
        if item is None or item.asset_id is None or item.state == "stale":
            return None
        fingerprint = self.store.asset_fingerprint(item.asset_id)
        if fingerprint is None:
            return None
        limit = media.total_duration
        if not media.is_finished:
            limit = min(limit * 0.25, self.visible_until(media) or limit)
        seconds = playback.seconds_setting(self.library, previews.DURATION, 12, 6)
        choices = previews.segments(self.store.frames_for(media.id), self.store.shots_for(media.id), seconds, limit)
        try:
            budget = max(16, min(1024, int(self.library.setting(previews.BUDGET, "128"))))
        except (TypeError, ValueError):
            budget = 128
        return media.path, fingerprint, choices, self.store.frames_dir / "previews", budget << 20

    def scenes_for(self, media: Media, reveal: bool, individual: bool) -> tuple[list[scenes.Sequence], int]:
        if self.store is None or not self.enabled:
            return [], 0
        shots = self.store.shots_for(media.id)
        if not shots:
            return [], 0
        frames = {f.time: TimelineFrame(f.time, f.path, f.appeal) for f in self.store.frames_for(media.id)}
        for frame in self.store.timeline_for(media.id):
            frames.setdefault(frame.time, frame)
        return scenes.sequences(shots, sorted(frames.values(), key=lambda frame: frame.time),
                                self.store.excerpts_for(media.id),
                                None if reveal else self.visible_until(media), individual=individual)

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

    @property
    def dialogue_lead_in(self) -> float:
        """Seconds before a line that playback starts, so the scene is understood."""
        try:
            return min(30.0, max(0.0, float(self.library.setting(LEAD_IN_SETTING) or 3.0)))
        except ValueError:
            return 3.0

    def search_dialogue(self, text: str, limit: int = 60) -> DialogueResults:
        """Lines of dialogue matching what was typed, hiding those past the spoiler limit of unfinished titles."""
        match = dialogue.fts_query(text)
        if self.store is None or match is None:
            return DialogueResults([])
        indexed = self.store.connection().execute("SELECT COUNT(DISTINCT asset_id) FROM subtitle_tracks").fetchone()[0]
        found, broad = self.store.dialogue_search(match, limit * 2)
        results, hidden = [], 0
        for hit in found:
            media = self.library.media(hit.media_id)
            if media is None:
                continue
            until = self.visible_until(media)
            if until is not None and hit.end > until:
                hidden += 1
            elif len(results) < limit:
                results.append((hit, media))
        return DialogueResults(results, hidden, broad, indexed)

    def visible_until(self, media: Media | None) -> float | None:
        """With spoiler protection, how far into ``media`` frames may come from (None = anywhere)."""
        if media is None or not self.spoiler_protection or media.is_finished:
            return None
        return max(media.total_duration * SPOILER_SHARE, media.position)


@dataclass(slots=True)
class DialogueResults:
    hits: list[tuple[DialogueHit, Media]]
    hidden: int = 0        # matches withheld by spoiler protection
    broad: bool = False    # too many matches to rank: ask for more words
    indexed: int = 0       # titles whose dialogue has been read (0: nothing to search yet)


def _title(media: Media) -> str:
    if media.is_episode:
        return "  ·  ".join(p for p in (media.show_title or "", media.episode_code, media.title) if p)
    return media.title
