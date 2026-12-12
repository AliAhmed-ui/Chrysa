"""Playback settings and navigation derived from indexed shots."""

from bisect import bisect_left
from math import ceil

RESUME_REWIND = "somnium.resume_rewind"
DIALOGUE_REPLAY = "somnium.dialogue_replay"
NORMALIZE = "somnium.normalize_audio"
SPEECH_EQ = "somnium.speech_eq"


def seconds_setting(library, key: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, min(30, int(library.setting(key, str(default)))))
    except (TypeError, ValueError):
        return default


def resume_at(position: float, last_watched: float | None, now: float, rewind: int) -> float:
    if last_watched is None or now - last_watched < 120 or position < 2 * rewind:
        return position
    return max(0.0, position - rewind)


def generated_chapters(shots, duration: float) -> list[float]:
    if not shots or duration < 180:
        return []
    spacing = max(150, ceil(duration / 12))
    starts = [shot.start for shot in shots]
    chapters = [0.0]
    for position in range(spacing, int(duration) - 45, spacing):
        first = bisect_left(starts, position - 30)
        last = bisect_left(starts, position + 30)
        shot = min(shots[first:last], key=lambda s: abs(s.start - position) - (12 if s.kind == "fade" else 0),
                   default=None)
        if shot is not None:
            chapters.append(shot.start)
    return chapters if len(chapters) > 1 else []


def gain_for_loudness(integrated: float, peak: float) -> float:
    """A conservative playback gain toward −23 LUFS and below −2 dBTP."""
    return 10 ** (min(6.0, -23.0 - integrated, -2.0 - peak) / 20)
