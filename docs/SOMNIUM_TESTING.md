# Somnium — testing

## How to run

```
.venv/bin/python -m unittest discover -s tests -t .          # everything (offscreen Qt)
.venv/bin/python -m unittest tests.test_somnium tests.test_somnium_worker tests.test_somnium_ui
native/somnium-worker/build/somnium-worker-tests              # C++ unit tests (built with the worker)
```

`tests/helpers.py` sets `CHRYSA_SOMNIUM_NO_ENGINE=1`, so the many windows built by UI tests never start an
analysis worker. Somnium's own tests start engines and workers explicitly. `test_somnium_worker` and the
fingerprint-parity test skip themselves when the worker is not built or ffmpeg/libx264 is missing.

## What is covered

| Suite | Kind | Covers |
| --- | --- | --- |
| `native/somnium-worker/tests/worker_tests.cpp` (58 checks) | C++ unit | JSON parse/dump incl. surrogate escapes and non-UTF-8 bytes; SHA-256 vectors (FIPS 180-2) incl. split updates; metrics verdicts (black, blown, flat, blurry, usable), letterbox handling, warmth sign, palette shares sum to 1, signature round-trip; candidate times; selection (duplicates collapse, rejected and undecodable excluded, chronological); `showinfo` parsing takes frame n:0; ffprobe parsing (cover art skipped, HDR, SAR, text vs picture subtitles, chapters, numeric strings) |
| `tests/test_somnium.py` (29) | Python unit + coordinator | store: sync add/change/move/remove, idempotence, quarantine refusal, queue order and back-off, one asset per content, checkpoints per stage+version, atomic frame replacement with rollback, reanalysis, cache clearing, hold on restart, missing files return, schema refusal; policy: latch timing, playback grace, CPU spike hysteresis, memory/heat/battery, all five modes, unknown readings; sysfs power and hwmon parsing; protocol round trip and version check; **Python ↔ C++ fingerprint parity** (small whole file, sampled sparse 3 GB, a real video); coordinator against `tests/fake_worker.py`: full run, **crash → resume from checkpoint**, **poison file set aside**, **hung worker replaced**, permanent failure recorded, playback hold + turning off stops the worker, **duplicates analysed once**, missing worker is not fatal, **media files only read** (hash + mtime) |
| `tests/test_somnium_worker.py` (8) | integration, real worker + generated clips | ready message; probe values; frames sorted, in range, hero written; **each stored JPEG is the frame at its reported time** and has the measured luma; black frames rejected and none stored; **cancel then resume at the checkpoint**; pause holds a job; zero-filled "interrupted download" and missing files fail cleanly without killing the worker; protocol errors reported, not fatal; closing stdin ends the worker; originals unchanged, nothing written beside them |
| `tests/test_somnium_ui.py` (19) | offscreen Qt | exact names and order; equal segments, labels fit, size restraint; keyboard and signals; the thumb glides and turns around mid-flight; Chrysa default and old-mode mapping; clicking each segment; Ctrl+1/2/3 + Ctrl+D present; **state kept across destinations** (search, scroll, detail page, Veil query); switching never stops downloads or the engine; rapid switching settles (fade gone); **play from a moment → back to SOMNIUM**; open in Chrysa (movie, episode→show); SOMNIUM states off/unavailable/learning/empty; overview built from real frames with **spoiler protection**; title sheet hides and reveals later frames; **broken somnium.db never blocks Chrysa/Veil**; settings persist |
| `tests/test_apple_download_mode.py` | existing, updated | the former Browse/Library test, rewritten for three destinations with the same intent |

## Results

See `SOMNIUM_PERFORMANCE.md` for measurements and `progress.md` for the latest full-suite run.

The expansion adds integration tests for timeline image timestamps and checkpoint resume, native audio
levels, Scene Explorer navigation and spoiler filtering, visual embedding rank and deduplication,
transcription timing and cancellation checkpoints, cinematic similarity evidence, favourite and preference
retention, recap corroboration, and recovery of post-credits scenes. Model weights are optional and the
regression suite does not download them. Real-model measurements were made in a scratch environment.

## What tests do not prove

* **Visual quality.** It was checked by rendering the real window offscreen at 1920×1048 against a copy
  of the real data directory and looking at the images (Chrysa, Veil, SOMNIUM states, overview, title
  sheet, the control mid-transition). Live on-screen smoothness at 180 Hz was not measurable here (GNOME
  Wayland blocks unattended screen capture).
* **Frame choice is good taste.** The tests prove frames are correct, distinct, sharp enough and at the
  right time. Whether they are the *right* moments is judged by eye on the real library, and the
  limitations are listed in `SOMNIUM_ANALYSIS.md`.
