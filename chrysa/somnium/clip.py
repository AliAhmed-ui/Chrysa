"""Opt-in local CLIP model assets and isolated CPU inference."""

from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Event

from .model_runtime import download, run

VERSION = 1
DIMENSIONS = 512
REVISION = "6b7c523703ae26e39be4b03774966f8571c7f523"
SOURCE = "https://huggingface.co/Xenova/clip-vit-base-patch32"
FILES = (
    ("tokenizer.json", 2224119, "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"),
    ("onnx/text_model_quantized.onnx", 64504507, "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a"),
    ("onnx/vision_model_quantized.onnx", 89117001, "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"),
)
DOWNLOAD_BYTES = sum(size for _, size, _ in FILES)
PACKAGES = ("onnxruntime==1.24.4", "tokenizers==0.22.2")


def ready(directory: Path) -> bool:
    if not (directory / "runtime" / ".installed").is_file():
        return False
    try:
        for name, size, _ in FILES:
            info = (directory / Path(name).name).lstat()
            if info.st_size != size or not stat.S_ISREG(info.st_mode):
                return False
    except OSError:
        return False
    return True


def install(directory: Path, cancel: Event, progress: Callable[[str], None]) -> None:
    """Install only after the user selects Install in Somnium settings."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, size, expected in FILES:
        progress(f"Downloading {Path(name).name}…")
        url = f"{SOURCE}/resolve/{REVISION}/{name}?download=true"
        download(url, directory / Path(name).name, size, expected, cancel)

    runtime = directory / "runtime"
    if not (runtime / ".installed").is_file():
        progress("Installing the local CPU runtime…")
        run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:",
             "--target", str(runtime), "--upgrade", *PACKAGES], b"", cancel, 900.0)
        (runtime / ".installed").touch()


def remove(directory: Path) -> None:
    import shutil

    for name, _, _ in FILES:
        (directory / Path(name).name).unlink(missing_ok=True)
    runtime = directory / "runtime"
    if runtime.exists():
        shutil.rmtree(runtime)


def encode(directory: Path, kind: str, inputs: str | list[str], cancel: Event, threads: int = 2) -> bytes:
    if not ready(directory):
        raise RuntimeError("The local CLIP model is not installed")
    return run([sys.executable, "-m", "chrysa.somnium.clip", kind, str(directory), str(threads)],
               json.dumps(inputs).encode(), cancel, 120.0)


def _pixels(path: str):
    import numpy as np
    from PyQt6.QtCore import QSize, Qt
    from PyQt6.QtGui import QImage

    image = QImage(path)
    if image.isNull():
        raise ValueError(f"Could not read cached frame {Path(path).name}")
    image = image.scaled(QSize(224, 224), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                         Qt.TransformationMode.SmoothTransformation)
    image = image.copy((image.width() - 224) // 2, (image.height() - 224) // 2, 224, 224)
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    array = np.frombuffer(bits, dtype=np.uint8).reshape(224, 224, 3).astype(np.float32) / 255.0
    array -= np.array((0.48145466, 0.4578275, 0.40821073), dtype=np.float32)
    array /= np.array((0.26862954, 0.26130258, 0.27577711), dtype=np.float32)
    return array.transpose(2, 0, 1)


def _inference(kind: str, directory: Path, threads: int, inputs):
    sys.path.insert(0, str(directory / "runtime"))
    import numpy as np
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    filename = "text_model_quantized.onnx" if kind == "text" else "vision_model_quantized.onnx"
    session = ort.InferenceSession(str(directory / filename), options, providers=["CPUExecutionProvider"])
    if kind == "text":
        from tokenizers import Tokenizer

        tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=77)
        tokens = tokenizer.encode(inputs)
        ids = np.asarray([tokens.ids], dtype=np.int64)
        mask = np.asarray([tokens.attention_mask], dtype=np.int64)
        data = {"input_ids": ids, "attention_mask": mask}
        yield session.run(["text_embeds"], {key.name: data[key.name] for key in session.get_inputs()})[0]
    else:
        for start in range(0, len(inputs), 4):
            images = np.stack([_pixels(path) for path in inputs[start:start + 4]])
            yield session.run(["image_embeds"], {"pixel_values": images})[0]


def main() -> None:
    kind, directory, threads = sys.argv[1:]
    if kind not in ("text", "image"):
        raise ValueError("Expected a text or image inference request")
    if kind == "image" and hasattr(os, "nice"):
        os.nice(10)
    inputs = json.load(sys.stdin)
    import numpy as np

    for batch in _inference(kind, Path(directory), int(threads), inputs):
        norm = np.linalg.norm(batch, axis=1, keepdims=True)
        if batch.ndim != 2 or batch.shape[1] != DIMENSIONS or not np.isfinite(batch).all() or np.any(norm == 0):
            raise ValueError("CLIP returned an invalid embedding")
        sys.stdout.buffer.write((batch / norm).astype("<f2").tobytes())


if __name__ == "__main__":
    main()
