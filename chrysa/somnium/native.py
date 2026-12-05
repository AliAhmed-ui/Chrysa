"""Finding and building the native worker (``native/somnium-worker``).

``run.sh`` builds it during setup when CMake and a C++23 compiler are installed; Settings ▸ Somnium can
build it too. Chrysa never needs it: without the binary, Somnium simply says it is unavailable.

    python -m chrysa.somnium.native --build-if-needed
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

WORKER_ENV = "CHRYSA_SOMNIUM_WORKER"  # absolute path of a worker binary to use instead of the built one
SOURCE_DIR = Path(__file__).resolve().parents[2] / "native" / "somnium-worker"
BUILD_DIR = SOURCE_DIR / "build"
BINARY = BUILD_DIR / ("somnium-worker.exe" if sys.platform == "win32" else "somnium-worker")


def worker_path() -> Path | None:
    """The worker binary to run, or None if there is none."""
    override = os.environ.get(WORKER_ENV)
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() and os.access(path, os.X_OK) else None
    return BINARY if BINARY.is_file() and os.access(BINARY, os.X_OK) else None


def _sources() -> list[Path]:
    if not SOURCE_DIR.is_dir():
        return []
    return [p for p in SOURCE_DIR.rglob("*") if p.suffix in {".cpp", ".hpp", ".txt"} and BUILD_DIR not in p.parents]


def needs_build() -> bool:
    """No binary yet, or a source file is newer than it (an update brought new worker code)."""
    if os.environ.get(WORKER_ENV):
        return False
    if not BINARY.is_file():
        return True
    built = BINARY.stat().st_mtime
    return any(p.stat().st_mtime > built for p in _sources())


def can_build() -> tuple[bool, str]:
    """Whether this system has what the build needs; the reason when it does not."""
    if sys.platform != "linux":
        return False, "Somnium's analysis engine is currently built for Linux only."
    if not SOURCE_DIR.is_dir():
        return False, "The worker sources are missing from this copy of Chrysa."
    if not shutil.which("cmake"):
        return False, "CMake is not installed (Ubuntu: sudo apt install cmake ninja-build g++)."
    if not (shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")):
        return False, "No C++ compiler is installed (Ubuntu: sudo apt install g++)."
    return True, ""


def build(log: Callable[[str], None] = lambda _line: None, should_stop: Callable[[], bool] = lambda: False) -> tuple[bool, str]:
    """Configure and build the worker (Release). Returns (ok, message)."""
    ok, why = can_build()
    if not ok:
        return False, why
    generator = ["-G", "Ninja"] if shutil.which("ninja") and not (BUILD_DIR / "Makefile").exists() else []
    steps = (
        ["cmake", "-S", str(SOURCE_DIR), "-B", str(BUILD_DIR), *generator, "-DCMAKE_BUILD_TYPE=Release"],
        ["cmake", "--build", str(BUILD_DIR), "--target", "somnium-worker", "--parallel", "2"],
    )
    for step in steps:
        log(" ".join(step[:2]) + (" (configure)" if "-S" in step else " (compile)"))
        try:
            process = subprocess.Popen(step, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except OSError as error:
            return False, f"Could not run CMake: {error}"
        tail: list[str] = []
        assert process.stdout is not None
        for line in process.stdout:
            tail = (tail + [line.rstrip()])[-20:]
            if should_stop():
                process.kill()
                return False, "Build cancelled."
        if process.wait() != 0:
            return False, "The worker did not build:\n" + "\n".join(tail)
    if not BINARY.is_file():
        return False, "The build finished but produced no worker binary."
    return True, f"Built {BINARY}"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--build-if-needed" in argv and not needs_build():
        return 0
    ok, message = build(log=lambda line: print(f"[somnium] {line}", flush=True))
    print(f"[somnium] {message}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
