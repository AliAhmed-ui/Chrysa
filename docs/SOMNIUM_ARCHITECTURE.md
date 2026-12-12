# Somnium — architecture

Somnium is Chrysa's local cinematic intelligence. This document describes what exists in the repository
today (end of Phase 1), the decisions behind it, and where later phases attach. Status per phase is in
[`progress.md`](../progress.md).

## Three destinations

The top control is `[ SOMNIUM | Veil | Chrysa ]` (`chrysa/ui_apple/toggle.py`, `DestinationControl` +
`ModeSwitch`). Each destination is one page of the window's root `QStackedWidget`:

| Destination | Page | What it is |
| --- | --- | --- |
| SOMNIUM | `SomniumPage` (`ui_apple/somnium_page.py`) | new: what Somnium has studied |
| Veil | `DownloadPage` (`ui_apple/download_view.py`) | the former *Browse*, unchanged |
| Chrysa | `browser` (sidebar + `pages` stack) | the former *Library*, unchanged |

* Pages are created once and never rebuilt, so switching keeps scroll positions, search text, the open
  detail page, running searches and downloads exactly as they were (`MainWindow.show_destination`).
* Chrysa is still where the app opens. `set_library_mode(bool)` still works (True → Chrysa, False → Veil),
  as do `Ctrl+D` (Veil ↔ Chrysa) and the new `Ctrl+1/2/3`.
* Internal names were left alone on purpose: `Library`, `library.py`, `chrysa.db`, `download_view.py`,
  setting keys. Only user-facing labels changed.
* The two-way `SegmentedControl` is untouched; Veil's *Search | Paste Link* switch uses it.
* A destination change grabs the outgoing page once and fades that still over the incoming page
  (`Crossfade`, 200 ms, OutCubic). No layout or re-render happens during the fade; a new switch
  replaces the still, so rapid clicking never queues animations. Reduced motion skips it. Nothing ever
  fades over the video surface (it is a native X11 window).

## Process model

```
Chrysa (Python, PyQt6)                                     somnium-worker (C++23, separate process)
──────────────────────                                     ───────────────────────────────────────
MainWindow ── SomniumService (Qt signals) ── Engine thread ══ stdin/stdout JSON Lines ══ main loop
                │                              │  │                                     │  control thread (pause/cancel)
                │                              │  └─ SystemProbe + Policy (resources)    └─ ffprobe / ffmpeg (argv, no shell)
                └─ SomniumPage, settings      └─ SomniumStore → somnium.db, somnium/frames/
```

* **Separate process** for all media work: a crash, a hang or a runaway decode in the worker cannot take
  Chrysa down. The worker runs at `nice 10` and I/O priority *idle*, and it asks the kernel to terminate
  it if Chrysa dies (`PR_SET_PDEATHSIG`).
* **Pipes, not a socket.** The worker belongs to exactly one Chrysa. With stdin/stdout its lifetime is
  tied to ours (EOF on stdin ends it), there is no socket path to create, clean up or protect, a crash
  shows up as an observable exit, and the same code would work on Windows. Messages are small; pictures
  travel as file paths, never pixels.
* **No pybind11.** Nothing needs in-process calls yet. A binding would put native code back into Chrysa's
  process and lose the isolation.
* **Phase 1 needs only a C++23 compiler.** It does not link FFmpeg, OpenCV or ONNX Runtime. The worker
  drives the `ffmpeg`/`ffprobe` programs Chrysa already depends on and does its own pixel analysis.
  This machine has no FFmpeg/OpenCV development headers. Installing them would be a system change, and
  Phase 1 gains nothing from linking `libav*` directly (decoding is one keyframe per candidate). Phase 2's
  dense shot detection may justify direct `libavcodec` decoding; see the Phase 2 notes in `progress.md`.
* The **coordinator** (`chrysa/somnium/engine.py`) is one Python thread. It owns the worker process and
  is the only writer of analysis results. Every call from the window is a non-blocking command on a
  queue (`sync`, `set_playing`, `set_mode`, `set_enabled`, `reanalyse`, `clear_cache`, `retry_worker`).
* The worker is **started on demand** (work queued + policy allows), **stopped** after 45 s with nothing
  to do or 60 s on hold. So during a film, a game or an empty queue, no Somnium process exists at all.

## Protocol (version 1)

One JSON object per line, each with `"v": 1`. Unknown versions are rejected by both sides.

Chrysa → worker

| type | fields | meaning |
| --- | --- | --- |
| `job` | `id`, `path`, `stages` (`probe`, `frames`), `output_dir`, `options` {`threads`, `frame_count`, `candidates`, `frame_width`, `hero_width`}, `probe` (previous probe result), `resume` {stage: cursor} | analyse one file |
| `pause` / `resume` | — | hold / continue between units of work (the current ffmpeg call finishes) |
| `cancel` | `id` | stop that job at the next checkpoint; the ffmpeg child is killed |
| `ping` | `token` | answered by `pong` |
| `shutdown` | — | exit (closing stdin does the same) |

Worker → Chrysa

| type | fields |
| --- | --- |
| `ready` | `version`, `protocol`, `stages`, `versions` {stage: algorithm version}, `ffmpeg`, `ffprobe`, `tonemap`, `pid` |
| `stage_started`, `progress` (`done`, `total`), `checkpoint` (`cursor`), `stage_done` (`result`) | per stage |
| `job_done`, `job_failed` (`code`, `message`, `retryable`), `cancelled` | per job |
| `paused`, `resumed`, `pong`, `log`, `error` (`bad_message`, `protocol`, `unknown_type`), `bye` | control |

Error codes: `missing_file`, `unreadable`, `unsupported` (ffprobe cannot read it), `decode_failed`,
`disk_full`, `io`, `tool_missing`, `unsupported_stage`, plus `worker_crash` (assigned by Chrysa).

File names on Linux may contain bytes that are not UTF-8. Python sends them as lone surrogates
(`surrogateescape`). The worker turns them back into the original bytes and does the reverse when
answering, so every path survives the round trip unchanged (tested both ways).

## Storage

`~/.local/share/chrysa/somnium.db` is a separate SQLite file (WAL), so a Somnium migration, lock or
corruption can never stand between Chrysa and `chrysa.db`. A damaged `somnium.db` leaves Chrysa and Veil
working and shows SOMNIUM as unavailable (tested). Schema version 1:

| table | key | holds |
| --- | --- | --- |
| `assets` | `fingerprint` (unique) | one row per distinct *content*: duration, size, codec, HDR, probe JSON (audio/subtitle/chapter inventory), hero frame |
| `items` | `media_id` (= `chrysa.db` `media.id`) | the queue: path/size/mtime as last seen, state, priority, attempts, error, back-off |
| `stages` | (`asset_id`, `stage`) | state, **algorithm version**, last checkpoint cursor, summary |
| `frames` | (`asset_id`, `time`) | representative frames with their measurements and palette |

* **Identity.** Library ids are AUTOINCREMENT and never reused, so `items.media_id` is stable. *Content*
  is identified by fingerprint v1: SHA-256 over the size and sixteen 64 KiB samples (about 1 MiB read,
  whatever the size). A renamed or moved file keeps its analysis (Chrysa keeps the media id; Somnium only
  updates the path). A changed size or mtime triggers a 0.1 s re-probe, and an unchanged fingerprint
  keeps everything. Two copies of one film share an asset and are analysed once (tested).
* **Versions.** Each stage records the algorithm version that produced it. A new worker with a higher
  `frames` version re-runs only `frames`, not `probe`.
* **Transactions.** Probe results and frame sets are written in single transactions; a malformed result
  rolls back and leaves the previous frames in place (tested). Checkpoints are single-row upserts.
* **Regenerable vs. personal.** Everything in `somnium.db` today is regenerable. *Clear Somnium Cache*
  deletes it and the frame files, and the queue starts over. User data planned for later phases
  (favourite moments, notes, preferences, corrections) will live in separate tables that cache clearing
  never touches.
* Frames: `~/.local/share/chrysa/somnium/frames/<2 hex>/<fingerprint>/f<ms>.jpg` (960 px) and one
  `h<ms>.jpg` (1920 px) per asset. Nothing is written beside the media.
* Settings live in Chrysa's existing `settings` table: `somnium.enabled`, `somnium.mode`,
  `somnium.spoiler_protection`.

## The queue

States: `pending` → `scheduled` → `analyzing` → `partial` (between stages, interrupted or backing off) →
`completed`; plus `paused` (held by the policy), `failed`, and `stale` (requires reanalysis).

* **Registration.** After every Library scan, `MainWindow` calls `SomniumService.sync()`. Veil admissions
  reach the Library only through that scan (`mediaAdmitted` → `rescan`), and the scanner never sees the
  hidden `.chrysa-incoming` quarantine. So only validated media is ever queued, and `store.sync` also
  refuses any path inside a `.chrysa-incoming` folder.
* **Priority.** On the first look at an existing Library, recently watched items come first and *Other
  Videos* last. Anything that appears later (a new download) goes ahead of the backlog.
* **Order.** Interrupted items resume first, then `partial`, then by priority and registration time.
* **Failures.** A retryable failure (`disk_full`, `io`) backs off (60 s × 2ⁿ, 10 min for a full disk).
  Three failed attempts or three worker crashes on one item set it aside as `failed`. A missing file is
  re-queued when it reappears (a drive reconnected).
* **Crashes.** The worker is restarted with back-off (2ⁿ s, up to 5 min). Five crashes within ten minutes
  park the engine until the next start or a *Build* / retry. A job that is silent for 5 minutes is
  presumed hung, and the worker is killed and restarted.

## Resource policy

`chrysa/somnium/resources.py`. Readings come only from unprivileged, supported sources: `/proc/stat`,
`/proc/meminfo`, `/sys/class/power_supply`, `/sys/class/hwmon` (k10temp on this Ryzen), and GNOME
Mutter's `IdleMonitor` on the session bus for idle time on Wayland. Chrysa's player reports playback
directly. CPU load excludes Somnium's own worker (its utime + children's), so analysis never pauses
itself.

GPU utilisation is deliberately not read in Phase 1: no stage uses the GPU, and polling NVML/nvidia-smi
wakes the RTX 3050 Ti from runtime suspend. "Gaming" therefore shows up as sustained CPU load from other
processes. Wayland gives no reliable global way to detect fullscreen windows, so the policy does not
pretend to.

Every hold condition has **hysteresis** (a `Latch` with trip and clear times):

| condition | holds when | trips after | clears after |
| --- | --- | --- | --- |
| playback | Chrysa is playing | at once | 20 s after it stops |
| memory | MemAvailable < floor (1.5 GB; 0.8 GB in Performance) | at once | 20 s above 1.3 × floor |
| busy | other processes ≥ 55 % CPU | 8 s | 30 s at ≤ 30 % |
| heat | CPU ≥ 90 °C (95 in Performance) | 5 s | 60 s at ≤ 80 °C |
| battery | below the mode's floor | at once | 60 s above floor + 5 % |
| disk / budget | < 512 MB free / frames over budget (4 GB) | at once | — |

Modes: **Automatic** (default; 1 ffmpeg thread while you work, 2 while away on AC; on battery only while
away with > 50 %), **Idle Only** (≥ 5 min idle, AC only), **Balanced** (1 thread, battery > 40 %),
**Performance** (3–4 threads, ignores CPU load, still yields to playback), **Paused**.

A hold first sends `pause` (instant, no process churn). If the hold lasts 60 s, the job is set aside at
its checkpoint and the worker exits.

## Failure isolation

| Failure | Effect |
| --- | --- |
| worker binary missing / not built | SOMNIUM explains and offers *Build Analysis Engine*; nothing else changes |
| ffmpeg missing | engine reports it; items wait |
| worker crash / hang | restarted with back-off; poison files set aside |
| corrupt media | `unsupported`/`decode_failed`, item set aside, queue continues |
| `somnium.db` unreadable or newer | Somnium sits out; Chrysa and Veil unaffected |
| coordinator exception | engine marks itself unavailable; Chrysa unaffected |
| shutdown mid-job | job cancelled at its checkpoint; next start resumes there |

Nothing in acquisition, validation, admission, playback or Skip Intro imports or waits on Somnium. Its
only touch points are `MainWindow` calling `sync()` after scans and `set_playing()` around playback, both
non-blocking.

## Where later phases attach

The worker now also advertises `shots`, `timeline` and `audio` through its versioned ready message.
FFmpeg subprocesses pause with the active native job and resume without consuming timeout while
suspended. The coordinator runs subtitle extraction, optional CLIP inference, requested Whisper
transcription and Cinematic DNA as separate recoverable stages. Model subprocesses unload on exit.

Timeline thumbnails, previews, generated subtitle files and model-dependent indexes remain
regenerable. The cache manager can reclaim assets that have left the Library. Personal favourite
moments, viewing sessions and recommendation feedback live in separate tables and survive cache
clearing.

* New stages are added to the worker (`stages` in `ready`, a function per stage, a version constant) and
  to `engine.STAGES`. The queue, checkpoints, versions and failure handling need no changes.
* Phase 2 dialogue indexing adds an FTS5 table in `somnium.db`. The probe already records which
  subtitle tracks are text and which are pictures.
* Phase 3 models add a `models` table and a model-management section to Settings ▸ Somnium. Embedding
  inference belongs in the worker (ONNX Runtime 1.23 is installed as a runtime library on this machine;
  headers are not).
