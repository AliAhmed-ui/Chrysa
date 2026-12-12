# Somnium — models

Probing, shot detection, thumbnails, audio measurement and subtitle-based dialogue search use deterministic
signal processing. Two optional specialised models are available from Somnium Settings.

| Model | Purpose | Distribution | Provider |
| --- | --- | --- | --- |
| CLIP ViT-B/32, Xenova quantized ONNX, pinned revision `6b7c523…` | Visual Scene Search | 155.85 MB of MIT-licensed weights and tokenizer, plus CPU packages | ONNX Runtime CPU |
| Whisper base multilingual Q5_1, whisper.cpp 1.9.6 | Generate local subtitles on request | 59.71 MB of MIT-licensed weights plus a 10.06 MB verified source archive | whisper.cpp CPU |

Both installs stay under Chrysa’s data directory and verify the model files with SHA-256. Runtime
files and weights can be removed individually from Settings. Vision batches and spoken-language
recognition run in cancellable subprocesses. A search loads only the CLIP text tower, and embeddings
remain searchable without loading the vision tower.

Sources: [CLIP conversion](https://huggingface.co/Xenova/clip-vit-base-patch32),
[Whisper weights](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-base-q5_1.bin),
[whisper.cpp 1.9.6](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.6).

## Installation and runtime policy

* **Nothing is downloaded silently.** Settings ▸ Somnium will list each model with its purpose, source,
  licence, download size, memory needs and supported execution providers *before* anything is fetched.
  Downloading happens only on an explicit action.
* **Integrity.** Each model will carry a published checksum (SHA-256). A download that does not match is
  deleted. Formats are restricted to inert weights (ONNX, GGUF/GGML); no pickled Python, no remote code.
* **Memory.** At most one heavyweight model is resident at a time. Models load inside the worker, never
  inside Chrysa, and are released when the queue empties. The 4 GB VRAM budget of the RTX 3050 Ti is
  treated as shared with games and the desktop, not as Somnium's.
* **CPU first.** GPU execution is used only where it measurably helps on this machine, with CPU fallback
  always available. Search over already-indexed content needs only a compact text encoder, loaded on
  demand.
* **Everything else keeps working without them.** Frames, the Scene Explorer and subtitle-based dialogue
  search (Phase 2) need no model.

## Candidates for further comparison

The initial release uses the CPU models above. These alternatives remain candidates for wider quality and
performance comparisons, including whether GPU use would justify competing for 4 GiB of shared VRAM.

| Purpose | Candidates | Runtime | Notes to verify |
| --- | --- | --- | --- |
| image-text embeddings (Scene Search) | SigLIP / SigLIP 2 base, OpenCLIP ViT-B/32 or B/16, MobileCLIP | ONNX Runtime | text-tower size for on-demand queries; INT8 quality; licence of each checkpoint |
| speech-to-text (optional) | whisper.cpp `base`/`small` (quantised) | whisper.cpp (C/C++) | speed on the Ryzen 5 5600H vs. CUDA on 4 GB; language detection quality |
| vector search | brute-force cosine over float16, then HNSW (hnswlib) if needed | C++ | a library of ~300 items × ~100 frames is ~30k vectors: brute force may be enough |

Environment facts relevant to that choice (checked on this machine): ONNX Runtime **1.23** is installed
as a runtime library (`libonnxruntime1.23`), without development headers. CUDA-capable driver
**595.99.02**, RTX 3050 Ti 4096 MiB (2768 MiB already in use by the desktop when checked). No OpenCV.
