"""A typed local contract for other applications on this account (JARVIS), version 1.

Requests and replies are one JSON object per line. They arrive on Chrysa's existing
single-instance socket (``QLocalServer`` with owner-only access), or headless through
``python -m chrysa --bridge '<json>'`` when the window is not open. Only Chrysa's own
APIs are used: the Library, the Somnium store and its local CLIP encoder, the player and
the download client. Nothing here writes to the databases.

Operations:
    status              library counts, Somnium state, playback and downloads (when running)
    library.search      {query}                      titles, shows and episodes by name
    similar             {title | media_id | description}  titles ranked by Somnium's CLIP
                        centroids (visual) plus plot overlap, with the evidence for each
    scenes.search       {text}                       moments matching a visual description
    subtitles.search    {text}                       spoken lines (subtitles and transcripts)
    recommend           {}                           unfinished, then unwatched titles closest to what was finished
    downloads           {}                           Veil download states (window only)
    play                {media_id, start_at?}        Chrysa's own player (window only)
    control             {action: pause|resume|toggle|stop|seek|volume, value?}   (window only)
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path

VERSION = 1
READ_ONLY = {"moments", "dna", "transcription", "status", "library.search", "similar", "scenes.search", "subtitles.search", "recommend"}
WINDOW_ONLY = {"save_moment","rescan","veil_results","download_start","download_cancel","transcribe", "downloads", "play", "control"}
MAX_TEXT = 200
STOP = {"the", "and", "with", "from", "that", "this", "into", "their", "they", "when", "where", "while",
        "about", "after", "before", "his", "her", "its", "who", "what", "for", "are", "was", "has", "have"}


class BridgeError(ValueError):
    pass


def _text(request, key, required=True):
    value = request.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        raise BridgeError(f"{key} must be 1-{MAX_TEXT} characters")
    return " ".join(value.split())


def _int(request, key, low=0, high=2**31):
    value = request.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise BridgeError(f"{key} must be an integer")
    return value


def _words(text):
    return {w for w in re.findall(r"[a-z]{3,}", (text or "").casefold()) if w not in STOP}


def _media_row(media, details=None):
    row = {"media_id": media.id, "title": media.title, "kind": media.kind, "year": media.year,
           "duration_min": round((media.duration or 0) / 60), "progress": round(media.fraction, 2),
           "finished": bool(media.is_finished)}
    if media.show_title:
        row["show"] = media.show_title
    if details and details.plot:
        row["plot"] = details.plot[:280]
    return row


class Bridge:
    def __init__(self, library, store=None, window=None):
        self.library, self.window = library, window
        if store is None:
            from .somnium.store import SomniumStore
            data = library.paths.data_dir
            store = SomniumStore(data / "somnium.db", data / "somnium" / "frames") if (data / "somnium.db").exists() else None
        self.store = store

    # ── entry ─────────────────────────────────────────────────────────────
    def handle(self, request):
        try:
            if not isinstance(request, dict) or request.get("v") != VERSION:
                raise BridgeError("unsupported_version")
            op = request.get("op")
            if op in WINDOW_ONLY and self.window is None:
                return {"v": VERSION, "ok": False, "error": "window_required"}
            method = {"status": self.status, "library.search": self.search, "similar": self.similar,
                      "scenes.search": self.scenes, "subtitles.search": self.subtitles,
                      "recommend": self.recommend, "downloads": self.downloads, "play": self.play,
                      "save_moment": self.save_moment, "rescan": self.rescan, "veil_results": self.veil_results,
                      "download_start": self.download_start, "download_cancel": self.download_cancel, "control": self.control, "transcribe": self.transcribe, "moments": self.moments, "dna": self.dna, "transcription": self.transcription}.get(op)
            if method is None:
                raise BridgeError("unknown_op")
            return {"v": VERSION, "ok": True, **method(request)}
        except BridgeError as exc:
            return {"v": VERSION, "ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - the caller gets a typed failure, Chrysa keeps running
            return {"v": VERSION, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}

    # ── read-only ─────────────────────────────────────────────────────────
    def status(self, _request):
        reply = {"running": self.window is not None, "counts": self.library.counts()}
        if self.store is not None:
            reply["somnium"] = self.store.counts()
        if self.window is not None:
            player = self.window.player
            media = getattr(player, "_media", None)
            reply["playback"] = {"status": player.playback_status, "title": media.title if media else None,
                                 "media_id": media.id if media else None}
            service = getattr(self.window, "somnium", None)
            if service is not None:
                s = service.status()
                reply["somnium_service"] = {"enabled": s.enabled, "mode": s.mode, "state": s.state, "reason": s.reason}
            reply["downloads"] = self._download_rows()[:6]
        return reply

    def dna(self, request):
        from .somnium import cinema
        item = self.store.item(_int(request, "media_id")) if self.store else None
        if item is None or item.asset_id is None or item.state == "stale":
            raise BridgeError("media_not_analysed")
        summary = self.store.stage_summary(item.asset_id, cinema.STAGE)
        if not summary or "error" in summary:
            raise BridgeError("cinematic_profile_unavailable")
        return {"profile": summary}

    def moments(self, request):
        if self.store is None:
            raise BridgeError("somnium_unavailable")
        return {"moments": [{"media_id": m.media_id, "title": m.title, "seconds": m.time}
                            for m in self.store.favourite_moments()[:40]]}

    def save_moment(self, request):
        media = self.library.media(_int(request, "media_id"))
        seconds = _int(request, "seconds", 0, 86400)
        if self.store is None or media is None or seconds > media.total_duration:
            raise BridgeError("no_such_media_position")
        title = _text(request, "title")[:120]
        key = self.store.save_moment(media.id, media.path, seconds, None, title, "")
        if not any(m.id == key for m in self.store.favourite_moments()):
            raise BridgeError("moment_not_confirmed")
        return {"id": key, "title": title, "seconds": seconds}

    def rescan(self, request):
        self.window.rescan(manual=True)
        if not self.window.is_scanning:
            raise BridgeError("scan_not_running")
        return {"scanning": True}

    @staticmethod
    def download_key(target):
        return hashlib.sha256(target.encode()).hexdigest()[:20]

    def veil_results(self, request):
        page = self.window.download_page
        return {"results": [{"id": self.download_key(url), "title": page._titles.get(url, "")}
                            for url in list(page._results)[:30]]}

    def download_start(self, request):
        page = self.window.download_page
        key = _text(request, "id")
        target = next((url for url in page._results if self.download_key(url) == key), None)
        if not target:
            raise BridgeError("result_no_longer_available")
        if any(d.target == target and d.active for d in page.client.downloads):
            raise BridgeError("already_downloading")
        page.start_download(target)
        match = next((d for d in page.client.downloads if d.target == target and d.active), None)
        if match is None:
            raise BridgeError("Veil did not confirm a new download")
        return {"id": key, "name": match.name, "state": match.state}

    def download_cancel(self, request):
        key = _text(request, "id")
        match = next((d for d in self.window.download_page.client.downloads
                      if self.download_key(d.target) == key and d.active), None)
        if match is None:
            raise BridgeError("no_active_download")
        match.cancel()
        return {"id": key, "cancel_requested": match.discard and not match.active}

    def transcribe(self, request):
        media_id = _int(request, "media_id")
        service = getattr(self.window, "somnium", None)
        if service is None:
            raise BridgeError("somnium_unavailable")
        if request.get("action") == "queue":
            return {"message": service.request_transcription(media_id)}
        if request.get("action") == "cancel":
            service.cancel_transcription(media_id)
            return {"message": "Cancellation requested."}
        raise BridgeError("unknown_action")

    def transcription(self, request):
        if self.store is None:
            raise BridgeError("somnium_unavailable")
        state, _ = self.store.transcription_status(_int(request, "media_id"))
        return {"state": state or "no transcription"}

    def search(self, request):
        found = self.library.search(_text(request, "query"))
        rows = [_media_row(m) for m in found["movies"] + found["others"]][:12]
        shows = [{"show_id": s.id, "title": s.title, "year": s.year} for s in found["shows"]][:8]
        episodes = [_media_row(e) for e in found["episodes"]][:10]
        return {"titles": rows, "shows": shows, "episodes": episodes}

    def _centroids(self):
        """media_id -> unit CLIP centroid, from Somnium's finished vision stage."""
        import numpy as np
        rows = self.store.connection().execute(
            "SELECT i.media_id, s.summary FROM stages s JOIN items i ON i.asset_id = s.asset_id"
            " WHERE s.stage = 'vision' AND s.state = 'done'").fetchall()
        out = {}
        for row in rows:
            try:
                centre = json.loads(row["summary"] or "{}").get("centroid")
            except ValueError:
                continue
            if centre:
                out.setdefault(row["media_id"], np.asarray(centre, dtype=np.float32))
        return out

    def _candidates(self):
        """Movies plus one representative per show (its first episode), the units worth recommending."""
        items = list(self.library.movies())
        for show in self.library.shows():
            episodes = self.library.episodes(show.id)
            if episodes:
                items.append(episodes[0])
        return items

    def similar(self, request):
        import numpy as np
        reference, reference_id, words = None, None, set()
        if "media_id" in request:
            media = self.library.media(_int(request, "media_id"))
            if media is None:
                raise BridgeError("media_not_found")
            reference_id = media.id
            details = self.library.media_details(media.id)
            words = _words(details.plot if details else "")
        elif title := _text(request, "title", required=False):
            hits = self.library.search(title)
            match = next(iter(hits["movies"] + hits["others"]), None)
            if match is not None:
                reference_id = match.id
                details = self.library.media_details(match.id)
                words = _words(details.plot if details else "")
        description = _text(request, "description", required=False)
        if description:
            words |= _words(description)
        centroids = self._centroids() if self.store is not None else {}
        evidence = "plot"
        if reference_id is not None and reference_id in centroids:
            reference, evidence = centroids[reference_id], "visual+plot"
        elif description and centroids:
            from .somnium import clip
            directory = self.store.frames_dir.parent / "clip-v1"
            if clip.ready(directory):
                data = clip.encode(directory, "text", description[:MAX_TEXT], threading.Event())
                reference = np.frombuffer(data, dtype="<f2").astype(np.float32)
                reference /= max(np.linalg.norm(reference), 1e-6)
                evidence = "visual+plot"
        if reference is None and not words:
            raise BridgeError("need_reference")
        scored = []
        shows = {}
        for media_id, centre in centroids.items():
            media = self.library.media(media_id)
            if media is not None and media.show_id is not None:
                shows.setdefault(media.show_id, []).append(centre)
        shows = {sid: np.mean(vs, axis=0) / max(np.linalg.norm(np.mean(vs, axis=0)), 1e-6) for sid, vs in shows.items()}
        covered = 0
        for media in self._candidates():
            if media.id == reference_id:
                continue
            visual = None
            centre = shows.get(media.show_id) if media.kind == "episode" else centroids.get(media.id)
            covered += centre is not None
            if reference is not None and centre is not None:
                visual = float(np.dot(centre, reference))
            details = (self.library.media_details(media.id) if media.kind != "episode"
                       else self.library.show_details(media.show_id))
            overlap = sorted(words & _words(details.plot if details else ""))[:6]
            row = _media_row(media, details)
            if media.kind == "episode":
                row = {**row, "title": media.show_title, "kind": "show"}
            row.update(visual=None if visual is None else round(visual, 4), shared_terms=overlap)
            scored.append(row)
        # Visual scores are only comparable when most candidates have them; otherwise plot evidence ranks.
        use_visual = reference is not None and covered >= max(3, len(scored) // 2)
        candidates = len(scored)
        for row in scored:
            visual = row["visual"] or 0.0
            row["score"] = round((visual * (1.0 if reference_id is not None else 3.0) if use_visual else 0.0)
                                 + 0.04 * len(row["shared_terms"]), 4)
        scored.sort(key=lambda r: r["score"], reverse=True)
        evidence = evidence if use_visual else "plot"
        limit = request.get("limit", 8)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 40:
            raise BridgeError("limit must be 1-40")
        return {"reference_in_library": reference_id is not None, "evidence": evidence, "results": scored[:limit],
                "visual_coverage": f"{covered} of {candidates} titles have Somnium visual analysis"}

    def scenes(self, request):
        if self.store is None:
            raise BridgeError("somnium_unavailable")
        from .somnium import clip, semantic
        directory = self.store.frames_dir.parent / "clip-v1"
        if not clip.ready(directory):
            raise BridgeError("visual_search_model_not_installed")
        matches = semantic.search(self.store, directory, _text(request, "text"), threading.Event(),
                                  lambda media_id, when: True, limit=12)
        rows = []
        for match in matches:
            media = self.library.media(match.media_id)
            if media is not None:
                rows.append({**_media_row(media), "at_seconds": round(match.time, 1), "score": round(match.score, 3)})
        return {"scenes": rows}

    def subtitles(self, request):
        if self.store is None:
            raise BridgeError("somnium_unavailable")
        hits, more = self.store.dialogue_search(_text(request, "text"), limit=12)
        return {"lines": [{"media_id": h.media_id, "title": h.title, "at_seconds": round(h.start, 1),
                           "text": h.text[:200], "generated": h.generated} for h in hits], "more": more}

    def recommend(self, _request):
        import numpy as np
        resume = [_media_row(m) for m in self.library.continue_watching(limit=4)]
        centroids = self._centroids() if self.store is not None else {}
        finished = [m for m in self.library.movies() if getattr(m, "is_finished", False) and m.id in centroids]
        taste = None
        if finished:
            taste = np.mean([centroids[m.id] for m in finished], axis=0)
            taste /= max(np.linalg.norm(taste), 1e-6)
        fresh = []
        for media in self.library.movies():
            if getattr(media, "is_finished", False) or (media.position or 0) > 60:
                continue
            visual = float(np.dot(centroids[media.id], taste)) if taste is not None and media.id in centroids else None
            fresh.append({**_media_row(media, self.library.media_details(media.id)),
                          "taste_match": None if visual is None else round(visual, 4)})
        fresh.sort(key=lambda r: (r["taste_match"] is None, -(r["taste_match"] or 0)))
        return {"continue": resume, "unwatched": fresh[:6], "basis": f"{len(finished)} finished titles"}

    # ── window only ───────────────────────────────────────────────────────
    def _download_rows(self):
        page = getattr(self.window, "download_page", None)
        client = getattr(page, "client", None)
        if client is None:
            return []
        return [{"id":self.download_key(d.target), "name": d.name or "Untitled download", "state": d.state, "progress": round(d.progress, 3),
                 "speed_bps": d.speed, "eta": d.eta, "health": d.health} for d in list(client.downloads)]

    def downloads(self, _request):
        return {"downloads": self._download_rows()}

    def play(self, request):
        media = self.library.media(_int(request, "media_id"))
        if media is None:
            raise BridgeError("media_not_found")
        start = request.get("start_at")
        if start is not None and not (isinstance(start, (int, float)) and 0 <= start < 86400):
            raise BridgeError("start_at must be seconds")
        self.window.bring_to_front()
        if start is None:
            self.window.play(media)
        else:
            self.window.play_at(media.id, float(start))
        return {"playing": media.title, "media_id": media.id, "status": self.window.player.playback_status}

    def control(self, request):
        action = request.get("action")
        player = self.window.player
        status = player.playback_status
        if action == "toggle" or (action == "pause" and status == "Playing") or (action == "resume" and status == "Paused"):
            player.toggle_pause()
        elif action == "stop":
            if status != "Stopped":
                player.close_player()
        elif action == "seek":
            value = request.get("value")
            if not isinstance(value, (int, float)) or value < 0:
                raise BridgeError("seek needs seconds")
            player.seek(float(value))
        elif action == "volume":
            player.set_volume(_int(request, "value", 0, 100))
        elif action not in ("pause", "resume"):
            raise BridgeError("unknown_action")
        time.sleep(0.05)
        return {"status": player.playback_status}


def serve_connection(connection, bridge, on_raise):
    """Hook for app.py: answer one JSON line on an accepted QLocalSocket, or keep the legacy 'raise'."""
    from PyQt6.QtCore import QObject, pyqtSignal

    class Relay(QObject):
        done = pyqtSignal(bytes)

    relay = Relay(connection)
    buffer = bytearray()

    def write(reply):
        connection.write(reply)
        connection.flush()
        connection.disconnectFromServer()

    relay.done.connect(write)

    def ready():
        buffer.extend(bytes(connection.readAll()))
        if len(buffer) > 16384:
            connection.disconnectFromServer()
            return
        if b"\n" not in buffer:
            return
        line = bytes(buffer).split(b"\n", 1)[0].strip()
        if not line.startswith(b"{"):
            connection.disconnectFromServer()
            on_raise()
            return
        try:
            request = json.loads(line)
        except ValueError:
            request = None
        op = request.get("op") if isinstance(request, dict) else None
        if op in READ_ONLY - {"status"}:
            # Library and Somnium open one connection per thread, so a worker can read safely.
            def work():
                reply = Bridge(bridge.library, None, bridge.window).handle(request)
                relay.done.emit((json.dumps(reply) + "\n").encode())
            threading.Thread(target=work, name="chrysa-bridge", daemon=True).start()
        else:
            write((json.dumps(bridge.handle(request)) + "\n").encode())

    connection.readyRead.connect(ready)
    if connection.bytesAvailable():
        ready()


def headless(raw: str) -> int:
    from .config import get_paths
    from .library import Library
    try:
        request = json.loads(raw)
    except ValueError:
        request = None
    reply = Bridge(Library.open(get_paths())).handle(request)
    print(json.dumps(reply))
    return 0 if reply.get("ok") else 1


def socket_path():
    import os
    import tempfile
    return Path(tempfile.gettempdir()) / f"chrysa-{os.getuid()}"
