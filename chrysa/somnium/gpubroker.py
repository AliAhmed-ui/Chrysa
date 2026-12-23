"""Cooperative GPU and inference resource broker, contract version 1.

Shared verbatim by JARVIS, Joker and Chrysa. Standard library only, no daemon.

Each participant that holds or wants inference resources writes one lease file in
``$XDG_RUNTIME_DIR/gpu-broker`` (a per-user tmpfs, private to the account). A lease is
live while its process exists with the recorded start time and its heartbeat is newer
than its TTL. Heartbeats use CLOCK_MONOTONIC, which is system-wide and stops during
suspend, so a laptop sleeping does not expire a lease whose holder is still alive. Anything else is stale and removed by whichever participant notices it.
Mutations happen under an advisory lock, and files are replaced atomically.

Priorities (lower number wins):
    1  games and explicitly prioritized foreground workloads
    2  an active JARVIS interactive session
    3  Chrysa background AI processing
    4  Joker's background LLM

A lease only describes intent. Participants enforce it themselves, and they verify the
effect (for example, that VRAM was really released) through their own telemetry.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

VERSION = 1
FOREGROUND, JARVIS, CHRYSA, JOKER = 1, 2, 3, 4
NAMES = {FOREGROUND: "foreground", JARVIS: "jarvis", CHRYSA: "chrysa", JOKER: "joker"}
STATES = {"acquiring", "resident", "busy", "idle", "releasing"}
HOLDER = set("abcdefghijklmnopqrstuvwxyz0123456789-_.")


def directory() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    path = Path(base) / "gpu-broker"
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"broker directory must be private to this user: {path}")
    return path


def process_start(pid: int) -> int | None:
    """Kernel start time in clock ticks, which distinguishes a reused PID."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        return int(raw.rpartition(")")[2].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _owned_by_user(pid: int) -> bool:
    try:
        return os.stat(f"/proc/{pid}").st_uid == os.getuid()
    except OSError:
        return False


@contextmanager
def _locked(folder: Path):
    fd = os.open(folder / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _valid(row: dict) -> bool:
    return (isinstance(row, dict) and row.get("v") == VERSION and isinstance(row.get("holder"), str)
            and set(row["holder"]) <= HOLDER and 0 < len(row["holder"]) <= 40
            and row.get("priority") in NAMES and isinstance(row.get("pid"), int)
            and isinstance(row.get("heartbeat"), (int, float)) and isinstance(row.get("ttl"), (int, float))
            and 5 <= row["ttl"] <= 600 and row.get("state") in STATES)


def _live(row: dict, now: float) -> bool:
    return (_valid(row) and now - row["heartbeat"] <= row["ttl"] and _owned_by_user(row["pid"])
            and process_start(row["pid"]) == row.get("start"))


def leases(prune: bool = True) -> list[dict]:
    """Live leases sorted by priority. Stale and malformed files are removed when prune is set."""
    folder = directory()
    now = time.monotonic()
    rows, stale = [], []
    for path in folder.glob("*.json"):
        try:
            row = json.loads(path.read_text()[:4096])
        except (OSError, ValueError):
            row = None
        if row is not None and _live(row, now) and path.stem == row["holder"]:
            rows.append(row)
        else:
            stale.append(path)
    if prune and stale:
        with _locked(folder):
            for path in stale:
                try:
                    row = json.loads(path.read_text()[:4096])
                    if _live(row, time.monotonic()):
                        continue
                except (OSError, ValueError):
                    pass
                path.unlink(missing_ok=True)
    return sorted(rows, key=lambda row: (row["priority"], row["created"]))


def blocking(priority: int, *, busy_only: bool = False) -> list[dict]:
    """Live leases that outrank the given priority."""
    return [row for row in leases() if row["priority"] < priority and (not busy_only or row["state"] == "busy")]


class LeaseConflict(RuntimeError):
    def __init__(self, row: dict):
        super().__init__(f"{row['holder']} lease is held by PID {row['pid']}")
        self.row = row


class Lease:
    """A lease owned by this process. Call renew() well within ttl seconds."""

    def __init__(self, holder: str, priority: int, reason: str = "", ttl: int = 45, state: str = "acquiring"):
        if priority not in NAMES or not set(holder) <= HOLDER or not holder:
            raise ValueError("invalid lease holder or priority")
        self.folder = directory()
        self.path = self.folder / f"{holder}.json"
        self.row = {"v": VERSION, "holder": holder, "priority": priority, "pid": os.getpid(),
                    "start": process_start(os.getpid()), "created": time.time(), "heartbeat": time.monotonic(),
                    "ttl": ttl, "state": state, "reason": str(reason)[:160], "detail": {}}
        with _locked(self.folder):
            try:
                current = json.loads(self.path.read_text()[:4096])
            except (OSError, ValueError):
                current = None
            if current and _live(current, time.monotonic()) and current["pid"] != os.getpid():
                raise LeaseConflict(current)
            self._write()
        self.held = True

    def _write(self):
        staging = self.path.with_name(f".{self.path.name}.{os.getpid()}")
        fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(self.row, handle)
        os.replace(staging, self.path)

    def renew(self, state: str | None = None, **detail):
        if not self.held:
            return
        if state:
            if state not in STATES:
                raise ValueError("invalid lease state")
            self.row["state"] = state
        self.row["detail"].update({k: v for k, v in detail.items() if isinstance(v, (str, int, float, bool))})
        self.row["heartbeat"] = time.monotonic()
        with _locked(self.folder):
            try:
                current = json.loads(self.path.read_text()[:4096])
            except (OSError, ValueError):
                current = None
            if current and current.get("pid") != os.getpid() and _live(current, time.monotonic()):
                self.held = False
                raise LeaseConflict(current)
            self._write()

    def release(self):
        if not self.held:
            return
        self.held = False
        with _locked(self.folder):
            try:
                if json.loads(self.path.read_text()[:4096]).get("pid") == os.getpid():
                    self.path.unlink()
            except (OSError, ValueError):
                pass
