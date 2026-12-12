"""Verified downloads and cancellable local model subprocesses."""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from threading import Event
from time import monotonic
from urllib.request import urlopen


class Cancelled(Exception):
    pass


def run(command: list[str], data: bytes, cancel: Event, timeout: float) -> bytes:
    deadline = monotonic() + timeout
    pending: bytes | None = data
    posix = os.name == "posix"
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=posix) as process:
        try:
            while not cancel.is_set() and monotonic() < deadline:
                try:
                    output, error = process.communicate(pending, timeout=min(0.2, max(0.001, deadline - monotonic())))
                    if process.returncode:
                        lines = error.decode(errors="replace").strip().splitlines()
                        raise RuntimeError(lines[-1] if lines else f"Process exited with status {process.returncode}")
                    return output
                except subprocess.TimeoutExpired:
                    pending = None
            if cancel.is_set():
                raise Cancelled
            raise TimeoutError("The local model operation timed out")
        finally:
            if process.poll() is None:
                if posix:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.communicate()


def download(url: str, destination: Path, size: int, expected: str, cancel: Event) -> None:
    if cancel.is_set():
        raise Cancelled
    if destination.is_file() and destination.stat().st_size == size:
        with destination.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() == expected:
                return
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            with urlopen(url, timeout=20) as response:
                digest = hashlib.sha256()
                length = 0
                while block := response.read(1024 * 1024):
                    if cancel.is_set():
                        raise Cancelled
                    length += len(block)
                    if length > size:
                        raise ValueError(f"Download exceeds the expected size for {destination.name}")
                    digest.update(block)
                    output.write(block)
            if length != size or digest.hexdigest() != expected:
                raise ValueError(f"Checksum verification failed for {destination.name}")
            output.close()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
