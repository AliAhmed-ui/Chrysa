"""Measured cinematic profiles and explainable local similarity."""

from __future__ import annotations

from collections import defaultdict
from math import exp, log
from statistics import mean, median

VERSION = 1
STAGE = "cinematic_dna"
ATMOSPHERES = ("Low-lit", "Slow Burn", "Fast Cutting", "Dialogue-led", "Quiet", "Warm-toned", "Cool-toned")


def measure(store, media_id: int, asset_id: int) -> dict:
    frames = store.frames_for(media_id)
    shots = store.shots_for(media_id)
    audio = store.stage_summary(asset_id, "audio")
    motion = store.stage_summary(asset_id, "shots").get("visual_change")
    cues = store.excerpts_for(media_id)
    source = store.asset_probe(asset_id) or {}
    duration = source.get("duration") or 0.0
    data = {}
    if frames:
        data.update(brightness=mean(f.luma for f in frames), contrast=mean(f.contrast for f in frames),
                    warmth=mean(f.warmth for f in frames), colour=mean(f.colourfulness for f in frames))
        palette: dict[str, float] = defaultdict(float)
        for frame in frames:
            for part in frame.palette:
                rgb = part.get("rgb", "")
                if len(rgb) == 7 and rgb.startswith("#"):
                    rgb = "#" + "".join(f"{int(rgb[i:i + 2], 16) // 32 * 32 + 16:02x}" for i in (1, 3, 5))
                    palette[rgb] += part.get("share", 0.0)
        data["palette"] = sorted(palette, key=palette.get, reverse=True)[:6]
    if shots:
        lengths = [shot.end - shot.start for shot in shots if shot.end > shot.start]
        if lengths:
            data.update(shot_median=median(lengths), shot_average=mean(lengths), shots=len(lengths))
    if motion is not None:
        data["visual_change"] = motion
    if cues and duration > 0:
        span, end = 0.0, 0.0
        for cue in cues:
            latest = min(cue.end, duration)
            span += max(0.0, latest - max(end, cue.start))
            end = max(end, latest)
        data["dialogue_coverage"] = span / duration
    if audio.get("windows", 0):
        data.update(silence=audio["silence"], audio_range=audio["range_db"])
        if "integrated_lufs" in audio:
            data["integrated_lufs"] = audio["integrated_lufs"]
    return data


def atmosphere(profile: dict) -> list[str]:
    light = profile.get("brightness")
    pace = profile.get("shot_median")
    change = profile.get("visual_change")
    dialogue = profile.get("dialogue_coverage")
    silence = profile.get("silence")
    warmth = profile.get("warmth")
    tags = []
    if light is not None and light < 0.30:
        tags.append("Low-lit")
    if pace is not None and pace >= 6 and change is not None and change < 0.09:
        tags.append("Slow Burn")
    if pace is not None and pace <= 2.5 and profile.get("shots", 0) >= 20:
        tags.append("Fast Cutting")
    if dialogue is not None and dialogue >= 0.50:
        tags.append("Dialogue-led")
    if silence is not None and silence >= 0.35 and (dialogue is None or dialogue < 0.25):
        tags.append("Quiet")
    if warmth is not None and abs(warmth) >= 0.08:
        tags.append("Warm-toned" if warmth > 0 else "Cool-toned")
    return tags


def similarity(a: dict, b: dict, shared: set[str], visual: float | None = None) -> tuple[float, list[str]]:
    """Combine available evidence. The score is a ranking signal, without probability semantics."""
    signals: list[tuple[float, float, str]] = []
    for key, scale, weight, label in (
        ("brightness", 0.28, 1.2, "Similar lighting"),
        ("warmth", 0.24, 1.0, "Similar colour temperature"),
        ("shot_median", 1.0, 1.5, "Comparable editing pace"),
        ("dialogue_coverage", 0.40, 0.9, "Similar dialogue coverage"),
        ("silence", 0.40, 0.7, "Similar quiet passages"),
        ("audio_range", 20, 0.7, "Comparable audio dynamics"),
    ):
        if key in a and key in b:
            distance = abs(a[key] - b[key])
            if key == "shot_median":
                distance = abs(log(max(0.2, a[key]) / max(0.2, b[key])))
            signals.append((exp(-distance / scale), weight, label))
    if shared:
        signals.append((1.0, 0.7, "Shared atmosphere · " + sorted(shared)[0]))
    if visual is not None:
        signals.append((max(0.0, min(1.0, visual)), 2.0, "Similar frame content"))
    if len(signals) < 2:
        return 0.0, []
    score = sum(value * weight for value, weight, _ in signals) / sum(weight for _, weight, _ in signals)
    reasons = [label for value, _, label in sorted(signals, reverse=True) if value >= 0.74][:2]
    return score, reasons
