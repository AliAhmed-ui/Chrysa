"""Short silent previews assembled from indexed shots on explicit request."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from threading import Event

from .model_runtime import run

ENABLED = "somnium.previews"
DURATION = "somnium.preview_duration"
BUDGET = "somnium.preview_budget_mb"


def segments(frames, shots, duration: int, limit: float) -> list[tuple[float, float]]:
    eligible = [frame for frame in frames if 2 < frame.time < limit - 1.0]
    ranked = sorted(eligible, key=lambda frame: -frame.appeal)
    needed = min(4, max(2, duration // 4))
    span = duration / needed
    choices = []
    for frame in ranked:
        position = frame.time
        shot = next((s for s in shots if s.start <= position < s.end), None)
        floor = max(0.0, shot.start) if shot else 0.0
        ceiling = min(limit, shot.end) if shot else limit
        length = min(ceiling - floor, span)
        if length < 1.5:
            continue
        start = max(floor, min(position - 0.45 * length, ceiling - length))
        if any(abs(start - earlier) < 10 + span for earlier, _ in choices):
            continue
        choices.append((start, length))
        if len(choices) == needed:
            break
    return sorted(choices)


def generate(video: str, fingerprint: str, choices: list[tuple[float, float]], cache: Path,
             budget_bytes: int, cancel: Event) -> Path:
    if not choices:
        raise ValueError("There are no suitable indexed moments for a preview yet.")
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{fingerprint}|v1|{choices}".encode()).hexdigest()
    target = cache / (key + ".mp4")
    if target.is_file():
        os.utime(target)
        return target
    command = ["ffmpeg", "-v", "error", "-nostdin", "-filter_complex_threads", "1"]
    filters = []
    for index, (start, length) in enumerate(choices):
        command.extend(["-threads", "1", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", "file:" + video])
        filters.append(f"[{index}:V:0]scale=640:360:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                       f"pad=640:360:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,setpts=PTS-STARTPTS[s{index}]")
    labels = "".join(f"[s{i}]" for i in range(len(choices)))
    filters.append(f"{labels}concat=n={len(choices)}:v=1:a=0[out]")
    with tempfile.TemporaryDirectory(prefix="preview-", dir=cache) as work:
        output = Path(work) / "preview.mp4"
        run([*command, "-filter_complex", ";".join(filters), "-map", "[out]", "-an", "-c:v", "libx264",
             "-preset", "veryfast", "-threads", "2", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output)],
            b"", cancel, 120.0)
        if output.stat().st_size > budget_bytes:
            raise OSError("This preview exceeds the storage budget.")
        output.replace(target)
    existing = sorted(cache.glob("*.mp4"), key=lambda file: file.stat().st_mtime, reverse=True)
    used = 0
    for file in existing:
        size = file.stat().st_size
        if used + size <= budget_bytes or file == target:
            used += size
        else:
            file.unlink(missing_ok=True)
    return target
