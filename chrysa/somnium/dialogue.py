"""Dialogue: subtitle cues from embedded tracks and sidecar files, ready for the FTS5 index.

Parsing is deliberately forgiving (real-world files are not clean): SRT, WebVTT and ASS/SSA are read from
text decoded as UTF-8 (with or without BOM), UTF-16 (BOM) or, failing that, Windows-1252. Formatting is
stripped, only the spoken words and their times are kept. Whole subtitle files are never stored.
"""

from __future__ import annotations

import html
import logging
import os
import re
import subprocess
from dataclasses import dataclass

from ..config import SUBTITLE_EXTENSIONS
from ..subtitles import find_external_subtitles

log = logging.getLogger("chrysa.somnium")

# Bump when the parsing or text clean-up changes what is stored; tracks are then re-read.
VERSION = 1
MAX_BYTES = 8 * 1024 * 1024        # a text subtitle track is far smaller; anything bigger is not text
EXTRACT_TIMEOUT = 120.0


@dataclass(frozen=True, slots=True)
class Cue:
    start: float
    end: float
    text: str


@dataclass(frozen=True, slots=True)
class TrackSource:
    """Where a subtitle track comes from, before it is read."""

    kind: str          # "embedded" | "external"
    ref: str           # embedded: the stream index (as text); external: the file path
    language: str
    label: str


# ---------------------------------------------------------------------------------------- decoding


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


# ---------------------------------------------------------------------------------------- parsing

_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_ARROW = re.compile(r"(\S+)\s*-->\s*(\S+)")
_TAGS = re.compile(r"<[^>]*>|\{[^}]*\}")
_SPACE = re.compile(r"\s+")


def _seconds(text: str) -> float | None:
    m = _TIME.fullmatch(text.strip())
    if not m:
        return None
    hours, minutes, seconds, fraction = m.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")) / 1000


def clean(text: str) -> str:
    """Spoken words only: no markup, music notes or speaker dashes at the start of a line."""
    text = html.unescape(_TAGS.sub("", text.replace("\\N", "\n").replace("\\n", "\n")))
    lines = [_SPACE.sub(" ", line).strip(" -–—♪#\t") for line in text.splitlines()]
    return " ".join(line for line in lines if line).strip()


def parse_srt(text: str) -> list[Cue]:
    """SRT and WebVTT (the cue structure is the same: a time line followed by text lines)."""
    cues: list[Cue] = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        m = _ARROW.search(lines[i])
        if not m:
            i += 1
            continue
        start, end = _seconds(m.group(1)), _seconds(m.group(2))
        i += 1
        body: list[str] = []
        while i < len(lines) and lines[i].strip():
            body.append(lines[i])
            i += 1
        if start is not None and end is not None:
            words = clean("\n".join(body))
            if words:
                cues.append(Cue(start, max(end, start), words))
    return cues


_ASS_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[.](\d{1,2})")


def parse_ass(text: str) -> list[Cue]:
    cues: list[Cue] = []
    fields: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if line.lower().startswith("format:") and "text" in line.lower():
            fields = [f.strip().lower() for f in line.split(":", 1)[1].split(",")]
        elif line.lower().startswith("dialogue:") and fields:
            parts = line.split(":", 1)[1].lstrip().split(",", len(fields) - 1)
            if len(parts) != len(fields):
                continue
            row = dict(zip(fields, parts, strict=True))
            times = [_ASS_TIME.fullmatch(row.get(k, "").strip()) for k in ("start", "end")]
            if not all(times):
                continue
            start, end = (int(h) * 3600 + int(m) * 60 + int(s) + int(f.ljust(2, "0")) / 100
                          for h, m, s, f in (t.groups() for t in times))
            words = clean(row["text"])
            if words:
                cues.append(Cue(start, max(end, start), words))
    cues.sort(key=lambda c: c.start)
    return cues


def parse(data: bytes) -> list[Cue]:
    """Cues from the bytes of a subtitle file; the format is recognised from the content."""
    text = decode_text(data)
    head = text[:4096].lower()
    if "[script info]" in head or "[events]" in text.lower()[:20000]:
        return parse_ass(text)
    return parse_srt(text)


# ---------------------------------------------------------------------------------------- sources


def sources_for(video_path: str, probe: dict) -> list[TrackSource]:
    """Text subtitle tracks of a video: embedded ones from the probe, then sidecar files."""
    found: list[TrackSource] = []
    for stream in probe.get("subtitles") or []:
        if not stream.get("text"):
            continue  # bitmap subtitles (PGS, VobSub) are pictures; reading them needs OCR
        label = stream.get("title") or stream.get("language") or f"Track {stream.get('index')}"
        found.append(TrackSource("embedded", str(stream["index"]), stream.get("language") or "", label))
    for external in find_external_subtitles(video_path):
        if os.path.splitext(external.path)[1].lower() in SUBTITLE_EXTENSIONS:
            found.append(TrackSource("external", external.path, "", external.label))
    return found


class Cancelled(Exception):
    pass


def read_cues(video_path: str, source: TrackSource, ffmpeg: str = "ffmpeg", cancel=None) -> list[Cue]:
    """Read one track. Raises OSError / subprocess errors for a track that cannot be read, and
    :class:`Cancelled` when ``cancel`` (a threading.Event) is set while ffmpeg is working."""
    if source.kind == "external":
        size = os.path.getsize(source.ref)
        if size > MAX_BYTES:
            raise OSError("subtitle file too large")
        with open(source.ref, "rb") as handle:
            return parse(handle.read())
    command = [ffmpeg, "-v", "error", "-nostdin", "-i", video_path, "-map", f"0:{source.ref}", "-f", "srt", "-"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,  # noqa: S603
                               preexec_fn=lambda: os.nice(10))
    waited = 0.0
    while True:
        try:
            data, _ = process.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            waited += 0.25
            if (cancel is not None and cancel.is_set()) or waited > EXTRACT_TIMEOUT:
                process.kill()
                process.communicate()
                if cancel is not None and cancel.is_set():
                    raise Cancelled from None
                raise
    if process.returncode != 0:
        raise OSError(f"ffmpeg exited with {process.returncode}")
    return parse(data[:MAX_BYTES])


def index_asset(store, asset_id: int, video_path: str, cancel=None, ffmpeg: str = "ffmpeg") -> int:
    """Read every text subtitle track of an asset into the store. Returns the cues kept.
    A track that cannot be read is skipped and logged; the rest are still indexed."""
    probe = store.asset_probe(asset_id) or {}
    total = 0
    for source in sources_for(video_path, probe):
        try:
            cues = read_cues(video_path, source, ffmpeg, cancel)
        except Cancelled:
            raise
        except (OSError, subprocess.SubprocessError) as error:
            log.info("[SOMNIUM] subtitles: skipping %s %s (%s)", source.kind, source.label, error)
            continue
        total += store.replace_track(asset_id, source.kind, source.ref, source.language, source.label, cues, VERSION)
    return total


# ---------------------------------------------------------------------------------------- queries

_WORD = re.compile(r"\w+", re.UNICODE)
_QUOTED = re.compile(r'"([^"]*)"')


def fts_query(text: str) -> str | None:
    """A safe FTS5 expression from what a person typed, or None when there is nothing to search for.

    Words are ANDed; "quoted words" are a phrase; the last word matches as a prefix while it is still
    being typed (no trailing space). User text is never passed to FTS5 as syntax.
    """
    parts: list[str] = []
    for quoted in _QUOTED.findall(text):
        words = _WORD.findall(quoted)
        if words:
            parts.append('"' + " ".join(words) + '"')
    rest = _QUOTED.sub(" ", text)
    words = _WORD.findall(rest)
    for i, word in enumerate(words):
        last = i == len(words) - 1 and not text.endswith((" ", '"')) and len(word) >= 2
        parts.append(f'"{word}"' + ("*" if last else ""))
    return " AND ".join(parts) or None
