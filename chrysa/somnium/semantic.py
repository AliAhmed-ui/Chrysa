"""Index cached frames with CLIP and rank local results by cosine similarity."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from . import clip
from .model_runtime import Cancelled
from .store import SomniumStore, TimelineFrame

VECTOR_BYTES = clip.DIMENSIONS * 2
MAX_FRAMES = 96


@dataclass(frozen=True, slots=True)
class SceneMatch:
    media_id: int
    time: float
    path: str
    score: float


def _representatives(frames: list[TimelineFrame]) -> list[TimelineFrame]:
    if len(frames) <= MAX_FRAMES:
        return frames
    # Divide by time rather than by frame count: a long run of rejected frames
    # should not steal the frame budget from the rest of the title.
    slots: dict[int, TimelineFrame] = {}
    width = max(1.0, (frames[-1].time - frames[0].time) / MAX_FRAMES)
    for frame in frames:
        slot = min(MAX_FRAMES - 1, int((frame.time - frames[0].time) / width))
        if slot not in slots or frame.appeal > slots[slot].appeal:
            slots[slot] = frame
    return list(slots.values())


def index(store: SomniumStore, media_id: int, directory: Path, cancel: Event,
          threads: int) -> list[tuple[float, str, bytes]]:
    frames = {f.time: TimelineFrame(f.time, f.path, f.appeal) for f in store.frames_for(media_id)}
    for sample in store.timeline_for(media_id):
        frames.setdefault(sample.time, sample)
    chosen = _representatives(sorted((f for f in frames.values() if Path(f.path).is_file()),
                                     key=lambda frame: frame.time))
    if not chosen:
        return []
    data = clip.encode(directory, "image", [f.path for f in chosen], cancel, threads)
    if len(data) != len(chosen) * VECTOR_BYTES:
        raise ValueError("The local encoder returned an incomplete scene index")
    return [(f.time, f.path, data[offset:offset + VECTOR_BYTES])
            for offset, f in zip(range(0, len(data), VECTOR_BYTES), chosen, strict=True)]


def centroid(samples: list[tuple[float, str, bytes]]) -> list[float] | None:
    if not samples:
        return None
    import numpy as np

    vectors = np.frombuffer(b"".join(sample[2] for sample in samples), dtype="<f2").reshape(-1, clip.DIMENSIONS)
    average = vectors.mean(axis=0, dtype=np.float32)
    length = np.linalg.norm(average)
    return (average / length).tolist() if length > 0 else None


def search(store: SomniumStore, directory: Path, text: str, cancel: Event,
           visible: Callable[[int, float], bool], limit: int = 36) -> list[SceneMatch]:
    import numpy as np

    data = clip.encode(directory, "text", text, cancel)
    if len(data) != VECTOR_BYTES:
        raise ValueError("The local encoder returned an incomplete query")
    query = np.frombuffer(data, dtype="<f2").astype(np.float32)
    cursor = store.embeddings(clip.VERSION)
    candidates = []
    while rows := cursor.fetchmany(512):
        if cancel.is_set():
            raise Cancelled
        rows = [row for row in rows if len(row["vector"]) == VECTOR_BYTES and visible(row["media_id"], row["time"])]
        if not rows:
            continue
        vectors = np.frombuffer(b"".join(row["vector"] for row in rows), dtype="<f2").reshape(-1, clip.DIMENSIONS)
        scores = np.einsum("ij,j->i", vectors.astype(np.float32), query)
        candidates.extend((SceneMatch(row["media_id"], row["time"], row["path"], float(score)), row["vector"])
                          for row, score in zip(rows, scores, strict=True) if score >= 0.18)

    candidates.sort(key=lambda result: -result[0].score)
    if not candidates:
        return []
    minimum = candidates[0][0].score - 0.06
    times: dict[int, list[float]] = defaultdict(list)
    fingerprints: set[bytes] = set()
    results = []
    for row, fingerprint in candidates:
        if len(results) >= limit or row.score < minimum:
            break
        previous = times[row.media_id]
        if (fingerprint in fingerprints or len(previous) >= 3
                or any(abs(row.time - time) < 12.0 for time in previous) or not Path(row.path).is_file()):
            continue
        results.append(row)
        fingerprints.add(fingerprint)
        previous.append(row.time)
    return results
