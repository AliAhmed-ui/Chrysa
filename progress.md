# Progress — Project Somnium

The specification is `featureexpansion.txt` (not committed). This file records what is done, what was
verified and how, what is open, and what comes next, so work can continue reliably across sessions.
Design details live in `docs/SOMNIUM_*.md`.

## Phase 0 — audit (done, 2026-12-06)

What the repository is (verified, not assumed from older descriptions):

* PyQt6 6.11 desktop app, Python 3.14 in `.venv`, libVLC player, SQLite (`chrysa.db`, schema 6, WAL,
  per-thread connections). The active GUI is `chrysa/ui_apple` (`design.ACTIVE`). The legacy `chrysa/ui`
  is untouched.
* Navigation before this work: a top "mode bar" with a two-way `SegmentedControl("Browse", "Library")` in
  `ModeSwitch`. The root `QStackedWidget` holds `browser` (sidebar + library pages), `player` and
  `download_page`. `set_library_mode(bool)` switched; `Ctrl+D` flipped.
* Acquisition: search → ranking → torrent/yt-dlp download into hidden `.chrysa-incoming` → `validate.py`
  (signatures, ffprobe, decode start/end, ClamAV) → `acquire.admit` → `DownloadPage.mediaAdmitted` →
  `MainWindow._media_admitted` → `rescan()`. The scanner skips hidden folders, so quarantine never
  reaches the Library.
* Playback: `PlayerPage.play(media, from_start)`, position saved every second; `intro.py` (FFT
  cross-correlation, season profiles, algorithm 4) with `IntroService` paused around playback.
* Background work: `QThread` workers and a thread-pool `ThumbnailService`.
* Toolchain here: g++ 15.2 (C++23 OK), clang 21, CMake 4.2, Ninja 1.13, ffmpeg/ffprobe 8.0 (with zscale,
  tonemap, libx264, libx265), SQLite 3.46 headers. **Missing:** FFmpeg dev headers, OpenCV, ONNX
  Runtime headers (runtime 1.23 is installed). RTX 3050 Ti 4 GB (driver 595.99.02), Ryzen 5 5600H, 14 GiB
  usable RAM, GNOME on Wayland with Mutter IdleMonitor on the session bus, k10temp, ACAD/BAT0.
* Baseline: **513 tests, OK (3 skipped), 349 s** (`.venv/bin/python -m unittest discover -s tests -t .`,
  offscreen).
* Integration conflicts identified and how they were resolved:
  * `SegmentedControl` is also Veil's *Search | Paste Link* switch, so it is untouched. A new
    `DestinationControl` was added for the three destinations.
  * Tests asserted the two-way switch (`toggle.isChecked()`). One test was rewritten for three
    destinations with the same intent: the first-visit folder prompt happens once, the control stays in
    sync, and the folder button works.
  * The player always returned to the Library. It now returns to the destination playback started from.
  * Windows built in tests must not start a worker: `tests/helpers.py` sets `CHRYSA_SOMNIUM_NO_ENGINE=1`
    (the same pattern as `CHRYSA_NO_UPDATE_CHECK`).

## Phase 1 — three destinations + native foundation (done)

| Item | Where | Verified by |
| --- | --- | --- |
| `[ SOMNIUM \| Veil \| Chrysa ]`, exact names and order, Chrysa default | `ui_apple/toggle.py` (`DestinationControl`, `ModeSwitch`) | `test_somnium_ui.Control`, screenshots |
| Browse→Veil, Library→Chrysa (labels only; internals unchanged) | `main_window.py` (`show_destination`, `set_library_mode` kept) | `test_apple_download_mode`, `Navigation.test_starts_in_chrysa_and_maps_the_old_modes` |
| Gliding, interruptible thumb; label cross-fade; hover/press; keyboard; Ctrl+1/2/3 | `DestinationControl` | `test_the_thumb_glides_and_can_be_turned_around`, keyboard test |
| Destination cross-fade (one grab, opacity only, interruptible, reduced-motion aware) | `main_window.Crossfade` | `test_rapid_switching_settles_cleanly`; timing in `SOMNIUM_PERFORMANCE.md` |
| State preserved across destinations (search, scroll, open detail page, Veil query) | pages are never rebuilt | `test_each_destination_keeps_its_state` |
| Switching never touches downloads or analysis | — | `test_switching_never_touches_downloads_or_analysis` |
| SOMNIUM destination: hero, Recently studied, Moments, title sheet; states off / empty / unavailable / studying | `ui_apple/somnium_page.py` | `test_somnium_ui.Destination`, screenshots |
| Play from a moment in Chrysa's player, back to SOMNIUM after | `MainWindow.play_at`, `PlayerPage.play(start_at=)` | `test_play_from_a_moment_returns_to_somnium` |
| Open in Chrysa (movie page / show page) | `MainWindow.open_in_chrysa` | `test_open_in_chrysa_shows_the_existing_details` |
| Settings ▸ Somnium (on/off, mode, spoilers, queue, reanalysis, storage, engine, build) | `ui_apple/somnium_settings.py` | `test_settings_dialog_changes_are_kept` |
| Native C++23 worker, protocol v1 (JSON Lines on stdio), pause/resume/cancel/ping, nice 10 + idle I/O, dies with Chrysa | `native/somnium-worker` | `somnium-worker-tests` (58 checks), `test_somnium_worker` |
| Probe + fingerprint v1 | `probe.cpp` | C++ ffprobe parsing test; Python ↔ C++ fingerprint parity (whole and sampled 3 GB) |
| Representative frames + 1920 px hero; quality gate; de-duplication; HDR tone mapping | `frames.cpp`, `metrics.cpp` | `test_black_frames_are_rejected`, timestamp/identity test, synthetic HDR10 clip |
| Persistent queue with all specified states; per-stage versions; checkpoints; resume | `somnium/store.py`, `engine.py` | `test_somnium.Store`, `test_a_crash_resumes_from_the_last_checkpoint`, `test_cancel_then_resume_from_the_checkpoint` |
| Worker recovery: crash back-off, hang watchdog, poison-file set-aside | `engine.py` | `test_a_crashing_file_is_set_aside…`, `test_a_hung_worker_is_replaced` |
| Duplicate prevention, moves/renames, quarantine never queued, originals only read | `store.sync`, fingerprints | `test_duplicates_are_analysed_once`, `test_sync_*`, `test_media_files_are_only_read` |
| Resource policy with hysteresis; five modes | `somnium/resources.py` | `test_somnium.Resources` |
| Isolation: missing worker, broken `somnium.db` | `somnium_service.py` | `test_missing_worker_is_reported_not_fatal`, `test_a_broken_somnium_database_never_blocks_chrysa` |
| Build integration | `run.sh build_somnium_worker`, `python -m chrysa.somnium.native` | clean build 8.9 s |

Measured results are in `docs/SOMNIUM_PERFORMANCE.md`. The test inventory is in `docs/SOMNIUM_TESTING.md`.

### Phase 1 known limitations (honest list)

* Visual verification used Qt's offscreen renderer (the real widgets, fonts and theme, rendered to
  images). GNOME Wayland does not allow unattended screenshots of the live XWayland window, so on-screen
  animation smoothness at 180 Hz has **not** been measured. Per-frame costs were measured instead.
* No entry points from Chrysa's detail pages into SOMNIUM yet. They arrive with the features they open.
* The storage budget holds new analysis when frames exceed 4 GB; there is no automatic eviction yet.
* Orphaned assets (content whose Library item was removed) are kept so a re-added file is recognised.
  Nothing prunes them yet.
* The worker is Linux-only (POSIX spawn/poll, prctl). On Windows SOMNIUM shows itself unavailable.
* Directional motion blur (whip pans) is not detected. Gradient anisotropy was measured on the real
  library and rejected as a test because blinds and slats look the same (`SOMNIUM_ANALYSIS.md`).
* Frames with burned-in subtitles or title cards can be chosen (no text detection yet).
* Two damaged files were found in the real library (Somnium only reads them):
  * a 2160p HEVC MKV is an incomplete download (4.9 GB apparent, 832 MB allocated, zeroed header).
    ffprobe cannot open it, so it is marked *could not be read*.
  * a 1080p H.264 MP4 decodes only near its start (invalid NAL units after that). 30 of 36 candidates
    were undecodable and 6 frames were kept from the intact
    part. This prompted the change to try keyframes only once a file is evidently damaged (132 s → 62 s).

### Phase 1 measurements (details in `docs/SOMNIUM_PERFORMANCE.md`)

Movie 10.3 s and episode 6.1 s median (real library, 30 items). Worker peak RSS 8.9 MB, no GPU use,
~570 KB of frames per title. Idle coordinator 0.30 % of one core with no worker process. Resource
snapshot 0.5 ms (was 53 ms; the ACPI adapter read was the cause). Destination switch 12–22 ms median.
SOMNIUM reload 7 ms.

**Full suite after Phase 1: 569 tests, OK (3 skipped), 399 s** (baseline was 513). C++:
`somnium-worker-tests` 58 checks, 0 failed.

## Next: Phase 2 — scenes and dialogue (not started)

1. **Shot boundaries.** A new worker stage `shots`: low-resolution (e.g. 160 px, gray + coarse
   chroma) dense decode at 6–8 fps through a single ffmpeg pipe (`-vf fps=…,scale=…`). Adaptive content
   detection on histogram + layout distance with a rolling median threshold. Fades and dissolves via
   luma ramps and gradual distance accumulation. Checkpoint every N seconds of media. Evaluate whether
   linking `libavcodec` directly is worth the dependency (it needs `libavformat-dev` etc.; ask first).
2. Representative frames per shot (reuse `metrics.cpp`), grouped into *visual sequences* (not claimed as
   narrative scenes) by adjacency + similarity. Store `shots` and `sequences` tables.
3. **Scene Explorer** in SOMNIUM and as an entry point from Chrysa's detail pages (ContactSheet is ready
   for virtualised large sets), with spoiler controls.
4. **Subtitles.** Extract text tracks (probe already lists them: `text: true`) with
   `ffmpeg -map 0:s:N -f srt`, parse SRT/ASS/WebVTT, add external files (reuse `chrysa/subtitles.py`
   discovery) and index in **FTS5** in `somnium.db` (store cue text + times, not whole files).
5. **Dialogue Search** with exact, keyword and prefix queries. Opens at cue start minus a configurable
   lead-in.
6. **Timeline thumbnails** for the player's scrub bar: a sprite sheet per item from the shot stage's
   decode.

Acceptance for Phase 2: shot-detection F1 on a hand-labelled set of real clips (report the numbers);
dialogue search latency < 50 ms on the full library; cue-to-playback offset within ±0.5 s.
