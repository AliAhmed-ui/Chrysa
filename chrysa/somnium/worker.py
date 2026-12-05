"""The worker process and its protocol (version 1): JSON Lines over the worker's stdin and stdout.

Why pipes and not a socket: the worker belongs to exactly one Chrysa, so its lifetime is tied to ours
(stdin closing ends it, and it asks the kernel to stop it if Chrysa dies), there is no socket path to
manage or secure, and a crash shows up as an exit we can observe. Messages are small; frames travel as
file paths, never as pixels.

Chrysa -> worker:  job, pause, resume, cancel, ping, shutdown
worker -> Chrysa:  ready, stage_started, progress, checkpoint, stage_done, job_done, job_failed, cancelled,
                   paused, resumed, pong, log, error, bye
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
import time
from collections.abc import Sequence

PROTOCOL = 1
READY_TIMEOUT = 15.0

log = logging.getLogger("chrysa.somnium")


class WorkerError(RuntimeError):
    pass


def encode(message: dict) -> str:
    return json.dumps({"v": PROTOCOL, **message}, separators=(",", ":")) + "\n"


def decode(line: str) -> dict | None:
    """One message, or None for a line that is not a protocol message of our version."""
    try:
        message = json.loads(line)
    except ValueError:
        return None
    if not isinstance(message, dict) or message.get("v") != PROTOCOL or "type" not in message:
        return None
    return message


class WorkerProcess:
    """One running worker. Messages arrive on :attr:`messages` (a thread-safe queue) as dicts; an
    ``{"type": "exit", "code": n}`` message is queued when the process ends, however it ends."""

    def __init__(self, command: Sequence[str]) -> None:
        self.command = list(command)
        self.messages: queue.Queue[dict] = queue.Queue()
        self.ready: dict = {}
        self._process: subprocess.Popen | None = None
        self._write = threading.Lock()
        self.started_at = 0.0

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self, timeout: float = READY_TIMEOUT) -> dict:
        """Start the process and wait for its ``ready`` message (which is returned)."""
        try:
            self._process = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="surrogateescape", bufsize=1, close_fds=True,
            )
        except OSError as error:
            raise WorkerError(f"could not start the worker: {error}") from error
        self.started_at = time.time()
        threading.Thread(target=self._read_stdout, name="somnium-worker-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="somnium-worker-err", daemon=True).start()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.kill()
                raise WorkerError("the worker did not start in time")
            try:
                message = self.messages.get(timeout=remaining)
            except queue.Empty:
                continue
            if message["type"] == "ready":
                if message.get("protocol") != PROTOCOL:
                    self.kill()
                    raise WorkerError(f"the worker speaks protocol {message.get('protocol')}, Chrysa {PROTOCOL}")
                self.ready = message
                return message
            if message["type"] == "exit":
                raise WorkerError(f"the worker exited during start-up (code {message.get('code')})")

    def send(self, message: dict) -> bool:
        """Write one message; False if the worker is gone."""
        process = self._process
        if process is None or process.stdin is None:
            return False
        try:
            with self._write:
                process.stdin.write(encode(message))
                process.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def stop(self, timeout: float = 3.0) -> None:
        """Ask the worker to finish (closing stdin), then kill it if it does not."""
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            self.send({"type": "shutdown"})
            try:
                if process.stdin:
                    process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout)
            except subprocess.TimeoutExpired:
                self.kill()

    def kill(self) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(2.0)
            except subprocess.TimeoutExpired:
                pass

    def cpu_seconds(self) -> float | None:
        """CPU time used by the worker and the ffmpeg processes it has finished with (Linux /proc)."""
        pid = self.pid
        if pid is None:
            return None
        try:
            with open(f"/proc/{pid}/stat", "rb") as handle:
                fields = handle.read().rsplit(b")", 1)[1].split()
        except OSError:
            return None
        ticks = os.sysconf("SC_CLK_TCK")
        # utime, stime, cutime, cstime are fields 14-17 of the line; after the ")" they start at index 11.
        return sum(int(fields[i]) for i in range(11, 15)) / ticks

    def _read_stdout(self) -> None:
        process = self._process
        assert process is not None and process.stdout is not None
        for line in process.stdout:
            message = decode(line)
            if message is None:
                log.warning("[SOMNIUM] unreadable worker message: %s", line.strip()[:200])
                continue
            self.messages.put(message)
        code = process.wait()
        self.messages.put({"v": PROTOCOL, "type": "exit", "code": code})

    def _read_stderr(self) -> None:
        process = self._process
        assert process is not None and process.stderr is not None
        for line in process.stderr:
            if line.strip():
                log.info("[SOMNIUM] worker: %s", line.rstrip()[:300])
