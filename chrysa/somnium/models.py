"""Somnium's optional local models from the command line (run.sh uses this; Settings ▸ Somnium does the same).

    python -m chrysa.somnium.models --status
    python -m chrysa.somnium.models --install [clip] [whisper]

CLIP ViT-B/32 powers Scene Search; Whisper base transcribes titles that have no subtitles. Both run on the CPU,
are verified by size and SHA-256, and live under Chrysa's data folder.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from ..config import get_paths
from . import clip, transcription

PACKS = {"clip": (clip, "clip-v1", "CLIP visual search"), "whisper": (transcription, "whisper-v1", "Whisper transcription")}


def directory(data_dir: Path, name: str) -> Path:
    return data_dir / "somnium" / PACKS[name][1]


def ready(data_dir: Path, name: str) -> bool:
    return PACKS[name][0].ready(directory(data_dir, name))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    data_dir = get_paths().data_dir
    names = [name for name in argv if name in PACKS] or list(PACKS)
    if "--status" in argv:
        for name in names:
            print(f"{name}: {'installed' if ready(data_dir, name) else 'not installed'}")
        return 0 if all(ready(data_dir, name) for name in names) else 1
    if "--install" not in argv:
        print(__doc__)
        return 2
    failed = 0
    for name in names:
        package, _, label = PACKS[name]
        if ready(data_dir, name):
            print(f"[somnium] {label}: already installed", flush=True)
            continue
        try:
            package.install(directory(data_dir, name), threading.Event(),
                            lambda line, label=label: print(f"[somnium] {label}: {line}", flush=True))
            print(f"[somnium] {label}: installed", flush=True)
        except Exception as error:  # a missing compiler, no connection: say so and carry on with the other pack
            failed += 1
            print(f"[somnium] {label} was not installed: {error}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
