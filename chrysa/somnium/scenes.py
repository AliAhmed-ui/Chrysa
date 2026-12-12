"""Group visually related shots and pick local thumbnails and dialogue excerpts."""

from bisect import bisect_left
from dataclasses import dataclass

from .dialogue import Cue
from .store import Shot, TimelineFrame


@dataclass(frozen=True, slots=True)
class Sequence:
    start: float
    end: float
    shots: int
    frame: TimelineFrame | None
    quote: str


def signature_distance(a: bytes, b: bytes) -> float:
    if len(a) != 64 or len(b) != 64:
        return 1.0
    # Match the worker's histogram and layout distance on its quantised signatures.
    histogram = sum(abs(a[i] ** 2 - b[i] ** 2) for i in range(16)) / (2 * 255 ** 2)
    layout = sum(abs(a[i] - b[i]) for i in range(16, 64)) / (48 * 255)
    return 0.5 * histogram + 0.5 * min(1.0, 3.0 * layout)


def sequences(shots: list[Shot], frames: list[TimelineFrame], cues: list[Cue], limit: float | None = None,
              *, individual: bool = False) -> tuple[list[Sequence], int]:
    """Return chronological visual groups and the number of entirely hidden groups."""
    if not shots:
        return [], 0
    groups = [[shots[0]]]
    for shot in shots[1:]:
        group = groups[-1]
        first, previous = group[0], group[-1]
        if (individual or shot.kind in ("fade", "dissolve") or abs(shot.start - previous.end) > 0.2
                or shot.end - first.start > 24 or signature_distance(first.signature, shot.signature) > 0.32):
            groups.append([shot])
        else:
            group.append(shot)

    frame_times = [frame.time for frame in frames]
    cue_times = [cue.start for cue in cues]
    result = []
    for group in groups:
        start = group[0].start
        if limit is not None and start >= limit:
            break
        end = group[-1].end if limit is None else min(limit, group[-1].end)
        first, last = bisect_left(frame_times, start), bisect_left(frame_times, end)
        # Prefer pictures away from cuts, but keep an in-range image for short shots.
        frame = max(frames[first:last], key=lambda f: f.appeal + 0.10 * min(f.time - start, end - f.time, 1.0),
                    default=None)
        first, last = bisect_left(cue_times, start), bisect_left(cue_times, end)
        quote = next((cue.text for cue in cues[first:last] if cue.end <= end), "")
        result.append(Sequence(start, end, sum(shot.start < end for shot in group), frame, quote))
    return result, len(groups) - len(result)
