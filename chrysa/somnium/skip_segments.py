"""Conservative evidence for optional recap and credits actions."""

import re

_RECAP = re.compile(r"\bpreviously (?:on|in)\b", re.IGNORECASE)
_CREDITS = re.compile(r"^(?:closing |end |final |mid[ -])?credits$", re.IGNORECASE)
_CREDIT_CUE = re.compile(r"^[\[(]\s*(?:(?:closing|end) credits|credits (?:roll|rolling))\s*[\])]$", re.IGNORECASE)


def recap(cues, opening, previous, intro: tuple[float, float] | None) -> tuple[float, float] | None:
    import numpy as np

    cue = next((cue for cue in cues if cue.start < 32 and _RECAP.search(cue.text)), None)
    if cue is None or not previous:
        return None
    stop = min(180.0, intro[0]) if intro and intro[0] > cue.start else 180.0
    candidates = [shot for shot in opening if cue.start - 2 <= shot.start < stop and 0.5 <= shot.end - shot.start <= 10]
    sources = [shot for shot in previous if len(shot.signature) == 64]
    if not candidates or not sources:
        return None
    reference = np.frombuffer(b"".join(shot.signature for shot in sources), dtype=np.uint8).reshape(-1, 64).astype(np.float32)
    reference /= 255.0
    reference[:, :16] **= 2
    durations = np.array([shot.end - shot.start for shot in sources])
    used = np.zeros(len(sources), dtype=bool)
    matches = []
    for shot in candidates:
        if matches and shot.start - matches[-1].end > 14:
            break
        # Very dark pictures tend to match unrelated black frames.
        if len(shot.signature) != 64 or sum(value ** 2 for value in shot.signature[:2]) > 0.86 * 255 ** 2:
            continue
        query = np.frombuffer(shot.signature, dtype=np.uint8).astype(np.float32) / 255.0
        query[:16] **= 2
        differences = np.abs(reference - query)
        distance = 0.25 * differences[:, :16].sum(axis=1) + 0.5 * np.minimum(1.0, 3.0 * differences[:, 16:].mean(axis=1))
        distance[used | (np.abs(durations - (shot.end - shot.start)) >= 1.5)] = 1.0
        index = int(distance.argmin())
        if distance[index] < 0.065:
            used[index] = True
            matches.append(shot)
    if len(matches) >= 4 and matches[0].start <= cue.end + 10 and matches[-1].end - matches[0].start >= 10:
        return max(0.0, min(cue.start, matches[0].start)), min(stop, matches[-1].end)
    return None


def credits(chapters: list[dict], duration: float) -> list[tuple[float, float | None]]:
    """Labelled credit chapters are reliable evidence. The following chapter stays playable."""
    matches = []
    for index, chapter in enumerate(chapters):
        if not _CREDITS.fullmatch(chapter.get("title", "").strip()):
            continue
        start = float(chapter.get("start", 0))
        end = float(chapter.get("end", 0))
        following = chapters[index + 1] if index + 1 < len(chapters) else None
        if following is not None:
            end = float(following.get("start", end))
        if start >= duration * 0.65 and 8 <= end - start and end <= duration + 1:
            matches.append((start, end if end < duration - 2 else None))
    return matches


def credit_card(cues, shots, duration: float) -> tuple[float, float] | None:
    """Use a late credit caption only when the picture also looks like a credit card.

    Return a location only when there is a later change to a clearly different shot.
    With no such boundary, the caption alone is insufficient to skip the tail.
    """
    marker = next((cue for cue in cues if cue.start >= duration * 0.75 and _CREDIT_CUE.fullmatch(cue.text)), None)
    if marker is None:
        return None

    def looks_like_credits(signature: bytes) -> bool:
        if len(signature) != 64:
            return False
        dark = sum(value ** 2 for value in signature[:3]) / 255 ** 2
        bright = sum(value ** 2 for value in signature[12:16]) / 255 ** 2
        layout = signature[16:]
        chroma = sum(max(layout[i:i + 3]) - min(layout[i:i + 3]) for i in range(0, 48, 3)) / (16 * 255)
        return dark >= 0.76 and 0.004 <= bright <= 0.20 and chroma < 0.10

    for index, shot in enumerate(shots):
        if shot.start <= marker.start < shot.end and shot.end - shot.start >= 8 and looks_like_credits(shot.signature):
            for following in shots[index + 1:]:
                if not looks_like_credits(following.signature) and following.end - following.start >= 2:
                    return marker.start, following.start
            break
    return None
