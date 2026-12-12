"""Optional offline speech-to-text, with bounded audio chunks and resumable checkpoints."""

from __future__ import annotations

import json
import os
import shutil
import tarfile
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from threading import Event

from .dialogue import Cue, clean
from .model_runtime import Cancelled, download, run

STAGE = "transcription"
VERSION = 1
WHISPER_VERSION = "1.9.6"
SOURCE = "https://github.com/ggml-org/whisper.cpp"
MODEL = "ggml-base-q5_1.bin"
WEIGHTS_SIZE = 59707625
WEIGHTS_HASH = "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898"
WEIGHTS_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
ARCHIVE_SIZE = 10064959
ARCHIVE_HASH = "7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445"
CHUNK = 60.0
OVERLAP = 2.0
LABEL = "Somnium transcription (generated)"


def executable(directory: Path) -> Path:
    return directory / ("whisper-cli.exe" if os.name == "nt" else "whisper-cli")


def ready(directory: Path) -> bool:
    try:
        return os.access(executable(directory), os.X_OK) and (directory / MODEL).stat().st_size == WEIGHTS_SIZE
    except OSError:
        return False


def install(directory: Path, cancel: Event, progress: Callable[[str], None]) -> None:
    if not shutil.which("cmake"):
        raise RuntimeError("CMake and a C++ compiler are required to build whisper.cpp.")
    directory.mkdir(parents=True, exist_ok=True)
    progress("Downloading multilingual Whisper base weights…")
    download(WEIGHTS_URL + MODEL + "?download=true", directory / MODEL, WEIGHTS_SIZE, WEIGHTS_HASH, cancel)
    if os.access(executable(directory), os.X_OK):
        return
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        work = Path(scratch)
        archive = work / "whisper.tar.gz"
        progress("Downloading whisper.cpp source…")
        download(f"https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v{WHISPER_VERSION}",
                 archive, ARCHIVE_SIZE, ARCHIVE_HASH, cancel)
        with tarfile.open(archive) as source:
            source.extractall(work, filter="data")
        progress("Building the CPU transcription engine…")
        build = work / "build"
        run(["cmake", "-S", str(work / f"whisper.cpp-{WHISPER_VERSION}"), "-B", str(build),
             "-DWHISPER_BUILD_TESTS=OFF", "-DWHISPER_BUILD_EXAMPLES=ON", "-DWHISPER_BUILD_SERVER=OFF",
             "-DBUILD_SHARED_LIBS=OFF", "-DGGML_OPENMP=OFF", "-DCMAKE_BUILD_TYPE=Release"],
            b"", cancel, 180.0)
        run(["cmake", "--build", str(build), "--target", "whisper-cli", "--config", "Release", "--parallel", "2"],
            b"", cancel, 1200.0)
        binary = next(build.rglob(executable(directory).name), None)
        if binary is None:
            raise RuntimeError("The build did not produce whisper-cli")
        binary.replace(executable(directory))


def remove(directory: Path) -> None:
    for path in (executable(directory), directory / MODEL):
        path.unlink(missing_ok=True)


def _timecode(seconds: float, separator: str) -> str:
    total = max(0, round(seconds * 1000))
    minutes, ms = divmod(total, 60000)
    hours, minutes = divmod(minutes, 60)
    seconds, ms = divmod(ms, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{ms:03}"


def subtitle_text(cues: list[Cue], vtt: bool = False) -> str:
    separator = "." if vtt else ","
    blocks = ["WEBVTT"] if vtt else []
    blocks.extend((("" if vtt else f"{i}\n")
                   + f"{_timecode(cue.start, separator)} --> {_timecode(cue.end, separator)}\n{cue.text}")
                  for i, cue in enumerate(cues, 1))
    return "\n\n".join(blocks) + "\n"


def _read_chunk(output: Path, offset: float, start: float, end: float, duration: float) -> tuple[str, list[Cue]]:
    data = json.loads(output.read_text(encoding="utf-8"))
    cues = []
    for segment in data.get("transcription", []):
        times = segment.get("offsets", {})
        a = max(0.0, offset + float(times.get("from", 0)) / 1000)
        b = min(duration, offset + float(times.get("to", 0)) / 1000)
        text = clean(segment.get("text", ""))
        if a < b and start <= (a + b) / 2 < end and text and text != "[BLANK_AUDIO]":
            cues.append(Cue(a, b, text))
    return data.get("result", {}).get("language", ""), cues


def _trim_silence(wav: Path) -> float | None:
    """Remove only leading near-silence and return the exact audio offset."""
    import numpy as np

    with wave.open(str(wav), "rb") as audio:
        params = audio.getparams()
        raw = audio.readframes(params.nframes)
    samples = np.frombuffer(raw, dtype="<i2")
    window = params.framerate // 50
    full = len(samples) // window * window
    if not full:
        return None
    signal = samples[:full].reshape(-1, window).astype(np.float32)
    audible = np.mean(signal * signal, axis=1) > 32 ** 2
    if not audible.any():
        return None
    first = int(audible.argmax())
    trim = max(0, first - 4) * window if first > 12 else 0
    if trim:
        with wave.open(str(wav), "wb") as audio:
            audio.setparams(params)
            audio.writeframes(raw[2 * trim:])
    return trim / params.framerate


def transcribe(store, asset_id: int, video: str, directory: Path, cancel: Event, threads: int,
               progress: Callable[[float], None]) -> tuple[str, list[Cue]]:
    """Extract and transcribe bounded PCM files. Audio is removed when each batch ends."""
    if not ready(directory):
        raise RuntimeError("Install the local Whisper model in Somnium Settings.")
    probe = store.asset_probe(asset_id) or {}
    duration = float(probe.get("duration") or 0.0)
    previous = store.cursor(asset_id, STAGE, VERSION) or {}
    start = float(previous.get("next", 0))
    language = previous.get("language", "")
    cues = [Cue(*values) for values in previous.get("cues", [])]
    if duration <= 0:
        raise RuntimeError("The video duration is unavailable")
    with tempfile.TemporaryDirectory(prefix="chrysa-whisper-") as folder:
        scratch = Path(folder)
        wav = scratch / "audio.wav"
        output = scratch / "subtitle"
        json_path = output.with_suffix(".json")
        while start < duration:
            if cancel.is_set():
                raise Cancelled
            end = min(duration, start + CHUNK)
            offset = max(0, start - OVERLAP)
            window = min(end + OVERLAP, duration) - offset
            run(["ffmpeg", "-v", "error", "-nostdin", "-threads", "1", "-ss", str(offset), "-i", "file:" + video,
                 "-t", str(window), "-map", "0:a:0", "-vn", "-ar", "16000", "-ac", "1",
                 "-c:a", "pcm_s16le", "-y", str(wav)], b"", cancel, 90.0)
            silence = _trim_silence(wav)
            detected, new_cues = "", []
            if silence is not None:
                json_path.unlink(missing_ok=True)
                command = [str(executable(directory)), "--model", str(directory / MODEL), "--file", str(wav),
                           "--threads", str(max(1, min(threads, 2))), "--language", language or "auto", "--no-gpu",
                           "--output-json", "--output-file", str(output)]
                if shutil.which("nice"):
                    command = ["nice", "-n", "10", *command]
                run(command, b"", cancel, 240.0)
                detected, new_cues = _read_chunk(json_path, offset + silence, start, end, duration)
            if cancel.is_set():
                raise Cancelled
            if not language and new_cues:
                language = detected
            for cue in new_cues:
                if not cues or cue.text.casefold() != cues[-1].text.casefold() or cue.start > cues[-1].end + 0.25:
                    cues.append(cue)
            start = end
            store.save_checkpoint(asset_id, STAGE, VERSION,
                                  {"next": start, "language": language, "cues": [(c.start, c.end, c.text) for c in cues]})
            progress(start / duration)
    return language, cues
