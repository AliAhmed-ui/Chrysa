"""The Somnium coordinator: one background thread that owns the worker process and the queue.

Everything the rest of Chrysa does with Somnium is a non-blocking call that drops a command on a queue
(:meth:`Engine.sync`, :meth:`Engine.set_playing`, ...). Results and status come back through the
``on_event`` callback, called from the engine thread (the Qt wrapper turns them into signals).

The worker is started only when there is work and the policy allows it, and stopped again when the queue
is empty or analysis has been on hold for a minute (a paused worker costs nothing, but a stopped one is
not even there). A worker that crashes is restarted with growing back-off; an item that crashes it three
times is set aside as failed so one damaged file cannot stall the whole queue.
"""

from __future__ import annotations

import logging
import queue
import shutil
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from . import store as st
from .resources import Decision, Policy, Snapshot, SystemProbe
from .store import MediaRef, SomniumStore
from .worker import WorkerError, WorkerProcess

log = logging.getLogger("chrysa.somnium")

# How many representative frames to keep per kind of item, and how many candidates to look at for them.
FRAME_PLAN = {"movie": (12, 36), "episode": (6, 18), "other": (4, 12)}
STAGES = ("probe", "frames")
MAX_ATTEMPTS = 3
HOLD_BEFORE_STOP = 60.0         # seconds on hold before the job is set aside and the worker stopped
IDLE_BEFORE_STOP = 45.0         # seconds with nothing to do before the worker is stopped
SILENCE_LIMIT = 300.0           # a running job that says nothing for this long is presumed stuck
MIN_FREE_DISK = 512 * 1024 ** 2
DEFAULT_BUDGET = 4 * 1024 ** 3  # bytes of frames before new analysis waits (Settings shows the figure)


@dataclass(slots=True)
class Status:
    enabled: bool = True
    mode: str = "automatic"
    state: str = "starting"         # off | unavailable | idle | working | holding | starting
    reason: str = ""
    current_media_id: int | None = None
    current_title: str | None = None
    progress: float | None = None
    counts: dict = field(default_factory=dict)
    worker: dict = field(default_factory=dict)
    decision: str = ""
    cache_bytes: int = 0

    def same_as(self, other: Status | None) -> bool:
        if other is None:
            return False
        a, b = self.as_tuple(), other.as_tuple()
        return a == b

    def as_tuple(self) -> tuple:
        progress = None if self.progress is None else round(self.progress, 2)
        return (self.enabled, self.mode, self.state, self.reason, self.current_media_id, progress,
                tuple(sorted(self.counts.items())), tuple(sorted(self.worker.items())), self.decision,
                self.cache_bytes // (1 << 20))


@dataclass(slots=True)
class _Job:
    id: str
    media_id: int
    title: str
    asset_id: int | None
    stages: list[str]
    sent_at: float
    last_message: float
    paused: bool = False
    paused_at: float = 0.0
    progress: float | None = None


class Engine:
    TICK = 0.25
    POLICY_INTERVAL = 2.0

    def __init__(
        self,
        store: SomniumStore,
        command: Callable[[], list[str] | None],
        on_event: Callable[[str, object], None] = lambda _kind, _payload: None,
        probe: SystemProbe | None = None,
        clock: Callable[[], float] = time.time,
        budget: int = DEFAULT_BUDGET,
    ) -> None:
        self.store = store
        self._command = command
        self._emit = on_event
        self._probe = probe
        self._clock = clock
        self.budget = budget
        self._commands: queue.Queue[tuple] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()  # _publish reads status() while holding it
        self._status = Status()
        self._published: Status | None = None

        # Engine-thread state.
        self._enabled = True
        self._playing = False
        self._policy = Policy()
        self._decision = Decision(False, 0, "Starting", "starting")
        self._next_policy = 0.0
        self._worker: WorkerProcess | None = None
        self._worker_error = ""
        self._crashes: list[float] = []
        self._restart_after = 0.0
        self._job: _Job | None = None
        self._job_serial = 0
        self._idle_since: float | None = None
        self._hold_since: float | None = None
        self._cache_bytes: int | None = None
        self._counts_dirty = True
        self._installed: tuple[float, bool] = (0.0, False)  # (checked at, worker binary present)

    # ------------------------------------------------------------ public, any thread

    def start(self, enabled: bool = True, mode: str = "automatic") -> None:
        self._enabled = enabled
        self._policy.set_mode(mode)
        with self._lock:
            self._status.enabled, self._status.mode = enabled, mode
        self._thread = threading.Thread(target=self._run, name="somnium-engine", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        if self._thread is None:
            return
        self._commands.put(("stop",))
        self._thread.join(timeout)
        self._thread = None

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def sync(self, refs: Iterable[MediaRef]) -> None:
        self._commands.put(("sync", list(refs)))

    def set_playing(self, playing: bool) -> None:
        self._commands.put(("playing", bool(playing)))

    def set_mode(self, mode: str) -> None:
        self._commands.put(("mode", mode))

    def set_enabled(self, enabled: bool) -> None:
        self._commands.put(("enabled", bool(enabled)))

    def reanalyse(self, media_id: int | None = None) -> None:
        self._commands.put(("reanalyse", media_id))

    def clear_cache(self) -> None:
        self._commands.put(("clear_cache",))

    def retry_worker(self) -> None:
        """Forget earlier crashes and missing-binary errors (after a build, or from Settings)."""
        self._commands.put(("retry_worker",))

    def status(self) -> Status:
        with self._lock:
            s = self._status
            return Status(s.enabled, s.mode, s.state, s.reason, s.current_media_id, s.current_title, s.progress,
                          dict(s.counts), dict(s.worker), s.decision, s.cache_bytes)

    # ------------------------------------------------------------ the thread

    def _run(self) -> None:
        try:
            self.store.hold_active(st.PARTIAL)  # whatever was mid-analysis last time resumes from its checkpoint
            if self._probe is None:
                self._probe = SystemProbe()
            while True:
                try:
                    command = self._commands.get(timeout=self.TICK)
                    if not self._handle_command(command):
                        break
                    while True:  # everything else that is waiting, before doing any work
                        if not self._handle_command(self._commands.get_nowait()):
                            return
                except queue.Empty:
                    pass
                self._step()
        except Exception:
            log.exception("[SOMNIUM] the coordinator stopped")
            self._set(state="unavailable", reason="Somnium stopped after an internal error. Restart Chrysa.")
            self._publish()
        finally:
            self._shutdown()

    def _step(self) -> None:
        self._drain_worker()
        now = self._clock()
        if now >= self._next_policy:
            self._next_policy = now + self.POLICY_INTERVAL
            self._evaluate(now)
        self._dispatch(now)
        self._publish()

    def _handle_command(self, command: tuple) -> bool:
        kind = command[0]
        if kind == "stop":
            return False
        if kind == "sync":
            changes = self.store.sync(command[1])
            self.store.retry_missing()
            if any(changes.values()):
                log.info("[SOMNIUM] queue: %(added)d new, %(changed)d changed, %(moved)d moved, %(removed)d removed",
                         changes)
            if self._job and self.store.item(self._job.media_id) is None:
                self._cancel_job("the item left the Library")
            self._counts_dirty = True
        elif kind == "playing":
            self._playing = command[1]
            self._next_policy = 0.0  # react now, not at the next interval
        elif kind == "mode":
            self._policy.set_mode(command[1])
            self._set(mode=command[1])
            self._next_policy = 0.0
        elif kind == "enabled":
            self._enabled = command[1]
            self._set(enabled=command[1])
            if not self._enabled:
                self._cancel_job("Somnium was turned off")
                self._stop_worker()
            self._next_policy = 0.0
        elif kind == "reanalyse":
            if self._job and (command[1] is None or command[1] == self._job.media_id):
                self._cancel_job("reanalysis requested")
            self.store.request_reanalysis(command[1])
            self._counts_dirty = True
        elif kind == "clear_cache":
            self._cancel_job("the cache was cleared")
            self.store.clear_cache()
            self._cache_bytes = 0
            self._counts_dirty = True
            self._emit("frames", None)
        elif kind == "retry_worker":
            self._installed = (0.0, False)
            self._crashes.clear()
            self._restart_after = 0.0
            self._worker_error = ""
        return True

    # ------------------------------------------------------------ policy

    def _evaluate(self, now: float) -> None:
        if not self._enabled:
            self._decision = Decision(False, 0, "Somnium is off", "off")
            return
        own = self._worker.cpu_seconds() if self._worker and self._worker.alive() else None
        snap = self._probe.snapshot(self._playing, own) if self._probe else Snapshot(now, playing=self._playing)
        decision = self._policy.decide(snap)
        if decision.run:
            if self._cache_bytes is None:
                self._cache_bytes = self.store.cache_bytes()
            try:
                free = shutil.disk_usage(self.store.frames_dir.parent).free
            except OSError:
                free = None
            if free is not None and free < MIN_FREE_DISK:
                decision = Decision(False, 0, "Waiting for free disk space", "disk")
            elif self._cache_bytes > self.budget:
                decision = Decision(False, 0, "Storage budget reached", "budget")
        if decision.code != self._decision.code:
            log.info("[SOMNIUM] %s", decision.reason)
        self._decision = decision

    # ------------------------------------------------------------ dispatch

    def _dispatch(self, now: float) -> None:
        decision = self._decision
        job = self._job
        if job is not None:
            if not decision.run:
                if not job.paused:
                    self._send({"type": "pause"})
                    job.paused, job.paused_at = True, now
                    self.store.set_state(job.media_id, st.PAUSED)
                    self._counts_dirty = True
                elif now - job.paused_at > HOLD_BEFORE_STOP:
                    # A long hold (a film, a game): set the job aside so not even an idle process remains.
                    self._cancel_job("on hold", state=st.PAUSED)
                    self._stop_worker()
            elif job.paused:
                self._send({"type": "resume"})
                job.paused = False
                job.last_message = now
                self.store.set_state(job.media_id, st.ANALYZING)
                self._counts_dirty = True
            elif now - job.last_message > SILENCE_LIMIT:
                log.warning("[SOMNIUM] the worker stopped answering; restarting it")
                self._worker_died(f"no answer for {int(SILENCE_LIMIT)} s", kill=True)
            return

        if not decision.run:
            if self._worker is not None:
                self._hold_since = self._hold_since or now
                if now - self._hold_since > HOLD_BEFORE_STOP:
                    self._stop_worker()
            return
        self._hold_since = None
        if now < self._restart_after or self._worker_error:
            return
        item = self.store.next_item(now)
        if item is None:
            if self._worker is not None:
                self._idle_since = self._idle_since or now
                if now - self._idle_since > IDLE_BEFORE_STOP:
                    self._stop_worker()
            return
        self._idle_since = None
        if not self._ensure_worker():
            return
        plan = self._plan(item)
        if plan is None:
            self.store.set_state(item.media_id, st.COMPLETED)
            self._counts_dirty = True
            self._emit("frames", item.media_id)
            return
        stages, payload = plan
        self._job_serial += 1
        job_id = f"{item.media_id}:{self._job_serial}"
        frames, candidates = FRAME_PLAN.get(item.kind, FRAME_PLAN["other"])
        message = {
            "type": "job", "id": job_id, "path": item.path, "stages": stages,
            "options": {"threads": max(1, decision.threads), "frame_count": frames, "candidates": candidates},
            **payload,
        }
        if not self._send(message):
            self._worker_died("the worker closed its input", kill=True)
            return
        self._job = _Job(job_id, item.media_id, item.title, item.asset_id, stages, now, now)
        self.store.set_state(item.media_id, st.SCHEDULED)
        self._counts_dirty = True

    def _plan(self, item: st.Item) -> tuple[list[str], dict] | None:
        """Which stages ``item`` still needs, and what the worker needs to run them. None = nothing left."""
        versions = self._worker_versions()
        if item.asset_id is None or item.state == st.STALE:
            return ["probe"], {}
        done = self.store.stage_versions(item.asset_id)
        if done.get("probe") != ("done", versions["probe"]):
            return ["probe"], {}
        needed = [s for s in STAGES[1:] if done.get(s) != ("done", versions[s])]
        if not needed:
            return None
        fingerprint = self.store.asset_fingerprint(item.asset_id) or ""
        resume = {s: self.store.cursor(item.asset_id, s, versions[s]) for s in needed}
        return needed, {
            "probe": self.store.asset_probe(item.asset_id) or {},
            "output_dir": str(self.store.asset_dir(fingerprint)),
            "resume": {s: c for s, c in resume.items() if c is not None},
        }

    def _worker_versions(self) -> dict[str, int]:
        ready = self._worker.ready if self._worker else {}
        versions = ready.get("versions") or {}
        return {stage: int(versions.get(stage, 1)) for stage in STAGES}

    # ------------------------------------------------------------ worker messages

    def _drain_worker(self) -> None:
        worker = self._worker
        if worker is None:
            return
        while True:
            try:
                message = worker.messages.get_nowait()
            except queue.Empty:
                return
            if self._worker is not worker:
                return  # replaced while draining
            self._on_message(message)

    def _on_message(self, message: dict) -> None:
        kind = message["type"]
        now = self._clock()
        if kind == "exit":
            self._worker_died(f"exit code {message.get('code')}")
            return
        if kind == "log":
            log.info("[SOMNIUM] worker: %s", message.get("message", ""))
            return
        if kind == "error":
            log.warning("[SOMNIUM] worker protocol error: %s", message.get("message"))
            return
        job = self._job
        if job is None or message.get("id") not in (None, job.id):
            return  # a late message about a job that was cancelled
        job.last_message = now
        versions = self._worker_versions()
        if kind == "stage_started":
            if not job.paused:
                self.store.set_state(job.media_id, st.ANALYZING)
                self._counts_dirty = True
        elif kind == "progress":
            total = max(1, int(message.get("total") or 1))
            stage_share = 1.0 / max(1, len(job.stages))
            index = job.stages.index(message["stage"]) if message.get("stage") in job.stages else 0
            job.progress = min(1.0, (index + int(message.get("done") or 0) / total) * stage_share)
        elif kind == "checkpoint":
            if job.asset_id is not None and message.get("stage") in versions:
                self.store.save_checkpoint(job.asset_id, message["stage"], versions[message["stage"]],
                                           message.get("cursor") or {})
        elif kind == "stage_done":
            stage, result = message.get("stage"), message.get("result") or {}
            if stage == "probe":
                job.asset_id = self.store.record_probe(job.media_id, result, versions["probe"])
                self.store.set_state(job.media_id, st.PARTIAL)  # leaves STALE; the remaining stages follow
            elif stage == "frames" and job.asset_id is not None:
                count = self.store.record_frames(job.asset_id, versions["frames"], result)
                self._cache_bytes = None  # measure again before the next job
                log.info("[SOMNIUM] %s: %d frames from %s candidates", job.title, count, result.get("candidates"))
                self._emit("frames", job.media_id)
        elif kind == "job_done":
            self._job = None
            item = self.store.item(job.media_id)
            if item is not None:
                if self._plan(item) is None:
                    self.store.set_state(job.media_id, st.COMPLETED)
                    self._emit("frames", job.media_id)
                elif item.state not in (st.STALE, st.PARTIAL):
                    self.store.set_state(job.media_id, st.PARTIAL)
            self._counts_dirty = True
        elif kind == "job_failed":
            self._job = None
            self._job_failed(job, message)
            self._counts_dirty = True
        elif kind == "cancelled":
            self._job = None

    def _job_failed(self, job: _Job, message: dict) -> None:
        code, text = message.get("code") or "failed", message.get("message") or ""
        log.warning("[SOMNIUM] %s: %s (%s)", job.title, text.splitlines()[0] if text else code, code)
        item = self.store.item(job.media_id)
        if item is None:
            return
        if code == "tool_missing":
            self._worker_error = "FFmpeg was not found. Install ffmpeg to let Somnium analyse videos."
            self.store.set_state(job.media_id, st.PARTIAL)
        elif message.get("retryable") and item.attempts + 1 < MAX_ATTEMPTS:
            delay = 600.0 if code == "disk_full" else 60.0 * 2 ** item.attempts
            self.store.set_state(job.media_id, st.PARTIAL, error_code=code, error=text, attempt=True,
                                 retry_after=self._clock() + delay)
        else:
            self.store.set_state(job.media_id, st.FAILED, error_code=code, error=text, attempt=True)

    def _worker_died(self, why: str, kill: bool = False) -> None:
        worker, self._worker = self._worker, None
        if worker is not None and kill:
            worker.kill()
        now = self._clock()
        job, self._job = self._job, None
        log.warning("[SOMNIUM] the worker stopped unexpectedly (%s)", why)
        if job is not None:
            item = self.store.item(job.media_id)
            if item is not None:
                if item.attempts + 1 >= MAX_ATTEMPTS:
                    self.store.set_state(job.media_id, st.FAILED, error_code="worker_crash",
                                         error="Analysing this file stopped the worker repeatedly.", attempt=True)
                else:
                    self.store.set_state(job.media_id, st.PARTIAL, error_code="worker_crash", error=why, attempt=True)
            self._counts_dirty = True
        self._crashes = [t for t in self._crashes if now - t < 600] + [now]
        if len(self._crashes) >= 5:
            self._worker_error = "The analysis engine stopped repeatedly. Somnium will try again next time Chrysa starts."
        else:
            self._restart_after = now + min(300.0, 2.0 ** len(self._crashes))

    # ------------------------------------------------------------ worker lifecycle

    def _ensure_worker(self) -> bool:
        if self._worker is not None and self._worker.alive():
            return True
        command = self._command()
        if not command:
            self._worker_error = ""
            self._set(state="unavailable")
            return False
        worker = WorkerProcess(command)
        try:
            ready = worker.start()
        except WorkerError as error:
            log.warning("[SOMNIUM] %s", error)
            self._worker_died(str(error))
            return False
        self._worker = worker
        log.info("[SOMNIUM] worker %s started (pid %s, ffmpeg %s)", ready.get("version"), worker.pid,
                 ready.get("ffmpeg") or "missing")
        if not ready.get("ffmpeg") or not ready.get("ffprobe"):
            self._worker_error = "FFmpeg was not found. Install ffmpeg to let Somnium analyse videos."
            self._stop_worker()
            return False
        return True

    def _worker_installed(self) -> bool:
        checked, present = self._installed
        now = time.monotonic()
        if now - checked > 5.0:
            present = bool(self._command())
            self._installed = (now, present)
        return present

    def _send(self, message: dict) -> bool:
        return self._worker.send(message) if self._worker is not None else False

    def _cancel_job(self, why: str, state: str = st.PARTIAL) -> None:
        job, self._job = self._job, None
        if job is None:
            return
        self._send({"type": "cancel", "id": job.id})
        if self.store.item(job.media_id) is not None:
            self.store.set_state(job.media_id, state)
        log.info("[SOMNIUM] set %s aside: %s", job.title, why)
        self._counts_dirty = True

    def _stop_worker(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.stop()
        self._idle_since = self._hold_since = None

    def _shutdown(self) -> None:
        job, self._job = self._job, None
        if job is not None:
            self._send({"type": "cancel", "id": job.id})
            try:
                self.store.set_state(job.media_id, st.PARTIAL)
            except Exception:
                pass
        self._stop_worker()
        self.store.close()

    # ------------------------------------------------------------ status

    def _set(self, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(self._status, key, value)

    def _publish(self) -> None:
        if self._counts_dirty:
            counts = self.store.counts()
            self._counts_dirty = False
        else:
            counts = self._status.counts
        job = self._job
        worker = self._worker
        if not self._enabled:
            state, reason = "off", "Somnium is off"
        elif self._worker_error:
            state, reason = "unavailable", self._worker_error
        elif not self._worker_installed():
            state, reason = "unavailable", "The analysis engine is not installed"
        elif job is not None and not job.paused:
            state, reason = "working", self._decision.reason if self._decision.run else ""
        elif job is not None or (not self._decision.run and counts.get("total", 0) > counts.get(st.COMPLETED, 0)
                                 + counts.get(st.FAILED, 0)):
            state, reason = "holding", self._decision.reason
        else:
            state, reason = "idle", ""
        info = {}
        if worker is not None:
            info = {"version": worker.ready.get("version", ""), "pid": worker.pid or 0,
                    "tonemap": bool(worker.ready.get("tonemap"))}
        with self._lock:
            s = self._status
            s.state, s.reason, s.counts, s.worker, s.decision = state, reason, counts, info, self._decision.code
            s.current_media_id = job.media_id if job else None
            s.current_title = job.title if job else None
            s.progress = job.progress if job else None
            s.cache_bytes = self._cache_bytes or 0
            snapshot = self.status()
        if not snapshot.same_as(self._published):
            self._published = snapshot
            self._emit("status", snapshot)
