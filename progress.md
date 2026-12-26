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

## Amendment: shared local intelligence (2026-12-06) — audit done, decision pending

Joker audited read-only (nothing in `~/Desktop/tools/joker` was changed). Findings in
`docs/SOMNIUM_SHARED_INTELLIGENCE.md`: Hermes-3-Llama-3.1-8B Q4_K_M, llama.cpp b12189 CUDA, one slot,
4096 context, 16/33 layers on GPU (~2.7 GB VRAM), ~9 tok/s, text only, no embeddings, server on a random
loopback port owned by Joker and gone when Joker closes. Consequences: no LLM on keystroke paths; image-text
embeddings and speech need specialised models; true single-instance sharing needs either a Joker change
(approval required) or an independent broker. Feature classification and options are in that document.
Phase 2 is deterministic and is not blocked by this.

Second amendment (same day): specialised models allowed wherever better; Chrysa outranks Joker at every AI
level; dynamic, verified VRAM arbitration; central model orchestrator. Design revised (SHARED_INTELLIGENCE §11):
Chrysa-owned orchestrator, Joker asked to yield through its existing D-Bus `llm unload`. One small Joker change
(`joker-ctl llm yield|resume`, dead-man timer 15 min) was **approved and made**; Joker suite 303 passed; live-GPU behaviour not yet observed. Orchestrator lands with Phase 3.

## Phase 2 — in progress (started 2026-12-06)

Done (deterministic, no model):

* **Dialogue index** (`chrysa/somnium/dialogue.py`, schema v2 in `store.py`): text subtitle tracks (embedded via
  ffmpeg, sidecar/`Subs` files via `chrysa/subtitles.py` discovery; bitmap tracks skipped, they need OCR) parsed from
  SRT / WebVTT / ASS, UTF-8/16/cp1252, markup stripped, stored as cues (words and times only) in an FTS5 table with
  diacritic folding and 2-/3-character prefix indexes. `fts_query` turns typed text into a safe expression (AND,
  "quoted phrase", prefix on the word being typed).
* **Engine stage** `dialogue`: runs in Chrysa on its own thread (nice 10 ffmpeg), after the worker's stages, honours
  pause/hold/cancel/clear-cache/shutdown, an unreadable subtitle never fails a title, and titles analysed before this
  stage existed are queued once at start-up.
* **Search** `SomniumStore.dialogue_search` → `(hits, broad)`: one hit per moment even if two tracks carry it; ranked
  by bm25 up to 5000 matches, beyond that cut off unranked and flagged `broad` (bm25 over every match of a common word
  measured ~170 ms on 450k cues; the rowid-restricted two-phase alternative measured 12–20 s and was rejected).
* Tests: `tests/test_somnium_dialogue.py` (14, incl. a real ffmpeg embedded+sidecar extraction, and < 50 ms for
  broad and narrow queries on a synthetic 450k-cue index). Existing Somnium tests: still passing (49 in the three
  Somnium modules).

* **Dialogue Search UI** (`somnium_page.py`, `somnium_service.search_dialogue`): a search field above the SOMNIUM
  overview; typing (140 ms debounce) replaces the overview with ranked lines, the searched words in bold, title and
  timecode under each. Click or Enter (top result) plays from the line minus a lead-in (default 3 s, setting
  `somnium_dialogue_lead_in`, 0-30). Spoiler protection hides lines past the limit of unfinished titles and says how
  many; "still being read" / "no lines match" / "add another word" notes. Results survive background refreshes; Esc
  clears. 2 UI tests; checked in an offscreen render (a first version collapsed wrapped quotes because a QPushButton
  ignores its layout's height; rows are now plain widgets).

* **Shots stage** (`native/somnium-worker/src/shots.cpp`, engine stage `shots`, schema v3 `shots` table): dense
  64x36 decode at 6/s in 240 s checkpointed segments; cuts, fades through black and dissolves from a luma
  histogram + 4x4 colour layout; a 64-byte signature per shot. Measured on 42 known transitions in clips built
  from real library footage: recall 0.93 (cuts 19/21, dissolves 13/14, fades 7/7); precision not measurable with
  that set (unlabelled real cuts inside the pieces). Heat (2 h 50): 1995 shots, ~15.6 min CPU (~11x real time).
  Backlog titles requeue one at a time when the queue is otherwise empty. C++ 74 checks pass; Python worker tests
  include a cut-clip + resume test. Details and limits in `SOMNIUM_ANALYSIS.md`.

* **Scene Explorer and visual sequences**: movie details, episode rows and SOMNIUM's title sheets open a
  chronological contact sheet. Related adjacent shots are grouped by their measured appearance. Switch
  to individual shots, view cached pictures and available text excerpts, or click through to playback.
  Spoiler protection limits both the pictures and the excerpts. Images load only for the visible rows.
* **Timeline thumbnails**: the independent C++ `timeline` stage measures and stores small JPEGs at
  a two-second interval on short titles, with coarser sampling over long titles. It checkpoints after
  each batch and shares the frame cache. The player decodes the nearest cached picture at or before
  the cursor on the artwork thread pool.
* **Shot detection v2**: normalised luma-pattern comparison helps identify low-light cuts and rejects
  sustained motion. On four hand-labelled 12-second excerpts with five hard cuts, five matched
  within 0.25 s and one extra cut was reported (F1 0.91, up from 0.20 on those same excerpts). This
  small set was used to tune the change. It cannot establish accuracy across the entire library.
* **Remaining Phase 2 validation**: full-library dialogue latency and cue-to-VLC offset. The live
  library database had 302 items and zero indexed cues when inspected. Existing FTS tests cover a
  generated index of 450,000 cues.

### Phase 2 plan (original)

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

## Phase 3 — local visual search and transcription

* Scene Search uses the separate image and text towers of CLIP ViT-B/32. The optional installer
  verifies 155.85 MB of weights and tokenizer data, and installs the CPU runtime under Chrysa’s
  data directory. Indexing samples at most 96 frames per title. SQLite stores normalized float16
  vectors with the model version and timestamps. Queries are local, filterable by media type,
  watch status, title/series, season and year, with spoiler limits applied before ranking.
* Whisper base multilingual Q5_1 runs through a local whisper.cpp 1.9.6 build. Transcription is
  explicitly queued per title when there is no indexed original text track. It checkpoints the
  timestamped cues after each bounded audio chunk. Generated subtitles appear under their own name
  in playback and can be exported as SRT or WebVTT. The player has a manual per-title subtitle delay.
* CPU measurements on this computer: CLIP encoded 12 frames in 1.05 s in one run, and took 0.56–0.59 s
  per text query. In a separate run while tests were active, the text process peaked at 158 MiB
  and the vision process at 210 MiB. Three of four hand-picked real-video queries ranked the expected
  excerpt first. The bar query did not. This is an initial quality check on 12 frames, not a
  full-library evaluation.
* Whisper detected English and transcribed the 11-second JFK fixture in 4.41 s at 195 MiB peak RSS.
  With a known 5 s silence inserted before the same speech, the first cue started at 4.98 s after
  compensating for the exact amount of leading silence removed. This checks the trimming offset on
  one fixture. Synchronization in mixed music and dialogue still needs broader validation.
* CPU inference keeps both models out of shared GPU memory. Somnium can hold background work when
  graphics are busy where AMD sysfs or active NVIDIA telemetry is available. CUDA or GPU model
  providers and the Joker yield workflow have not been validated here.

## Phase 4 — cinematic understanding

* The native audio stage measures silence, level spread, integrated loudness and true peak in the
  first audio track. Cinematic DNA combines available measurements with shot timings, colour and
  subtitle coverage. Atmosphere suggestions can be corrected, including removing all labels.
* The Library shows one populated Atmosphere shelf. Movie and episode details open Cinematic DNA and
  Find Similar. Similarity uses available profiles and optional CLIP centroids, with explanations
  drawn from the ranking signals. The Library currently stores no usable director, cast, or genre
  fields for this ranking.

## Phase 5 — playback

* The Apple player supports configurable resume rewind, dialogue replay with temporary subtitles,
  original and generated chapters, timeline preview, favourite moments, loudness normalization and
  a speech-frequency equalizer. Playback retains the established progress and Skip Intro behavior.
* Explicitly activated silent previews combine early, separated indexed moments into a small
  local video. A separate configurable LRU budget controls previews. A real test preview contained
  only a video stream and matched its four-second requested cut length.
* Skip Recap requires an opening recap announcement and four visually reused shots from the previous
  episode. Manual recap markers take precedence. Skip Credits uses labelled chapters or a late
  credits caption corroborated by a credit-card image signature. It preserves identified following
  content. General detection of unlabelled credits and recap detection without those signals remain open.

## Phase 6 — Personal Cinema Curator

Curated Library collections use actual time watched, completed titles, explicit feedback, recency and
measured similarity. The nearest recommended titles are balanced across release decades where available.
Unfinished titles are not treated as dislikes. Curator preferences can be disabled or reset independently
of the Library progress, and analysis cache clearing preserves saved moments, notes and feedback.

## Phase 7 — verification status

Offscreen Qt renders were inspected for Scene Explorer, visual search and the scrolling Settings
dialog. A small real-video corpus was used for shot and image-search checks. Full-library visual
search quality, real-library dialogue latency, long playback on the live GNOME display and GPU
inference remain unverified. The two optional model packs used for benchmarking were installed in
scratch space. Chrysa’s actual model directory was left available for explicit installation in Settings.

The expanded full suite ran 605 tests with 3 skips and no failures. A subsequent 36-test run passed
after the final scene-search layout, transcription timing and skip-evidence adjustments. The rebuilt
native worker passed 74 checks. In an isolated end-to-end run, a short video reached its probe, frames,
audio, shots, timeline, dialogue, Cinematic DNA and vision results in 6.13 s. Explicit transcription then
produced a searchable English track by 10.64 s total. SQLite reported `ok` from `integrity_check`.

## Chrysa Signature

The redesign uses the expanded Somnium working tree as its functional baseline. Signature replaces
the active appearance picker and animated theme scenery with one palette and bundled Inter and
Cormorant Garamond. The branch stays on `redesign/chrysa-signature`.

- **Shell and Chrysa.** The three-position navigation keeps its order, accessibility and keyboard
  semantics. The Library has a responsive feature stage, aligned shelves, quieter artwork cards
  and shared movie and series detail headers. The featured title has separate Details and title
  actions. The Activity log is collapsed initially and opens from the Library rail.
- **Veil.** Discovery and Paste Link share a header. Search results retain their ranked order by
  default. Title A–Z is a display option. The selected release has a direct download button,
  a scrollable diagnostics disclosure and a visible warning when the candidate carries one.
  Progress, validation and recovery actions use the existing pipeline.
- **Somnium.** Graphite surfaces, keyboard-operable contact sheets, editorial dialogue, timecodes
  and the revised Cinematic DNA view sit on the existing analysis service. The settings dialogue
  groups controls into preferences, queue and storage, and engine and models.
- **Playback.** Native title and transport overlays slide in and hide on idle. Captures separate
  the Qt chrome from the decoded libVLC frame. Timeline previews and playback commands continue
  through the existing player.
- **Review.** The compact Veil selection panel initially clipped the expanded report when a
  download was visible. It now scrolls and preserves the report's minimum height. Focused
  regression coverage protects the minimum layout, release ordering, and unchanged legacy wordmark.

See the [Signature design system](SIGNATURE_DESIGN_SYSTEM.md) and [visual QA captures](docs/signature-screenshots/README.md).

Verification completed with 602 Python tests discovered, 3 skipped and zero failures. The
pre-redesign baseline discovered 607 tests with 2 skipped and zero failures. The focused
Veil rerun passed 55 tests after the last layout adjustment. The freshly compiled native worker
passed all 74 checks. Offscreen captures cover 1280×720, 1920×1080 and 2560×1440. Live XWayland
checks covered a windowed and maximized shell, fullscreen playback and a silent preview. The
Signature application is open for inspection.

## Signature structural layout

The library sidebar is gone. The shared header centres an unboxed destination control and carries
search, activity and settings. Library Management and Watch Analytics are grouped under Settings.
The library uses a full-width feature with a local synopsis and spoiler-safe art selection. The
responsive resume shelf and one filtered poster collection replace the previous catalogue rows.
Veil separates its editorial masthead and search command from the release results. Somnium opens
on its contact sheet with a reference monitor beside it.

Live visual review prompted a shorter feature stage, a seamless artwork fade, and keyboard
regression coverage for header shortcuts and card actions. The [structural comparison and live
interaction captures](docs/signature-layout/README.md) document the result.

Regression verification discovered 602 tests with 3 skips and zero failures. After the final
focus fixes, the focused UI suite passed 96 tests. The native worker passed all 74 checks.
The redesigned application is open on GNOME Wayland through XWayland.

## Signature follow-up (2026-12-12, after the structural layout entry)

Codex continued after the entry above without recording it. Found in the working tree:

- **Grouped Collection.** The Library's single poster collection is now "The Collection" with three
  `CardGrid` sections in fixed order: Shows, Movies, Others (`pages.py`, `collection_grids`). Expandable
  search returns to the grouped collection. Tests: `test_home_collection_groups_shows_movies_and_others_in_order`,
  `test_expandable_search_returns_to_the_grouped_collection`.
- **Library tools in the header.** A "Library tools" text button sits in the shared header, visible only
  in Chrysa. It opens the library menu (fetch details and subtitles, folders, rescan) plus Watch Analytics
  (`main_window.py`, `_show_library_tools_menu`). The same actions stay under Settings. Test:
  `test_management_actions_and_activity_are_contextual`.
- `SIGNATURE_DESIGN_SYSTEM.md` describes both features. `theme.py`, `pages.py`, `main_window.py` and the
  two UI test modules were the last files edited (16:36–16:39).

Verification (Claude, 2026-12-12): the focused UI modules (`test_apple_ui_smoke`, `test_somnium_ui`,
`test_apple_download_mode`, `test_browse_ui`, `test_brand_label`, `test_apple_theme_manager`,
`test_apple_paste_link`) ran **104 tests, OK, 37 s** offscreen. The full suite and the native worker
were **not** re-run after these changes. Nobody has looked at a rendered capture of the grouped
Collection or the Library tools button yet. Neither appears in `docs/signature-layout/`.

Housekeeping: an untracked file named `erve Somnium before Signature redesign"` in the repo root holds
`less` help text. It came from a mistyped git command and can be deleted. Nothing is committed: the
Signature and Phase 2–7 work exists only as uncommitted changes on `redesign/chrysa-signature`.

## Posters for downloads (Claude, 2026-12-12)

- **When a Veil download starts or resumes**, the release name is classified (`releases.classify`) and the
  poster of its movie (Wikipedia) or show (TVMaze) is fetched into `metadata/poster-<movie|show>-<slug>[-year].jpg`
  unless that file is already there (`chrysa/posters.py`, `PosterService` in `ui_apple/services.py`, one lookup
  at a time on its own thread). Pasted links are skipped.
- **When the download lands**, the scan that admits it is followed by `posters.attach` for exactly the
  admitted paths (`Library.media_under`). A movie or the episode's show gets the cached poster, or one is
  looked up then. A title that already has a poster (a cover file beside the media or one from Fetch Details)
  is left alone. `set_show_poster` / `set_media_poster` write only the poster column. New rows are dated 0, so
  *Fetch Details* still fills in plots later. Fetch Details no longer clears a poster when it finds nothing.
- **Continue Watching** is a 2:3 poster shelf sized like the Collection grid. Episodes show their series'
  poster. A title without a poster gets the typographic cover instead of a video frame. The hero carousel is
  unchanged.
- Tests: `tests/test_posters.py` (10) plus two in `test_apple_ui_smoke` (poster cards, and the download → lookup
  → attach wiring). `CHRYSA_NO_POSTER_FETCH=1` (set in `tests/helpers.py`) keeps test windows offline. Live check:
  the real services returned the right posters for Heat, Arrival, Spider-Man No Way Home, Breaking Bad and The
  Bear (lower-case release titles), checked by eye. An offscreen render of the real library confirmed the poster shelf.
- Full suite after this change: **616 tests, OK (3 skipped), 414 s**. Not yet observed: a real Veil download end
  to end in the running app.

## Veil orb and release details, launch updates, yt-dlp updates, run.sh (Claude, 2026-12-12)

- **Veil.** The Signature redesign had dropped the scraping orb (`chrysa/orb.py`) and the results' health line.
  Both are back: the orb fills the empty results list while a search runs. Rows have three lines again: title,
  release spec (plus a warning note), and size · health · seeds/peers · source in their tones
  (`presentation.status_segments`). The *Release details* report is open from the start and fills the selection pane.
- **Chrysa updates.** The check now runs at **every launch** (5 s after the window opens) instead of once a day,
  and never installs on its own. `check_for_update(apply=False)` now reports BLOCKED for local edits or commits,
  so the prompt only offers what it can install. AVAILABLE brings up "Update and Restart / Later". Accepting runs
  the fast-forward, installs changed requirements (`_install_requirements`; the Windows shortcut skips run.sh)
  and restarts with `restart_command()` (run.sh on Linux/macOS, pythonw on Windows). The new copy waits up to
  30 s for the old one's lock (`CHRYSA_RESTARTED`). A ZIP copy is offered "Open Download Page". The menu item
  is now *Check for Updates at Launch*.
- **yt-dlp updates.** `updater.update_ytdlp` runs at every launch. It lists yt-dlp's release tags. If the
  checkout's last commit is older than the newest release and has no local edits, it fetches that tag (shallow
  only for a shallow clone) and fast-forwards the branch, or checks the tag out detached. A missing checkout is
  cloned at the newest release. On UPDATED a desktop notification "Veil is Updated" appears
  (`ui_apple/notify.py`: notify-send, or a tray message elsewhere).
  Live check on copies: fresh clone 16 s, 2026.10.26 → 2026.12.06 in 3.8 s, then "current" in 1.1 s; a full clone
  stays full and on `master`. (A first version fetched with --depth 1 and made a full clone shallow; fixed and tested.)
- **run.sh.** System packages now include git, cmake, ninja and a C++ compiler on apt/dnf/pacman/zypper, for
  Somnium's engine and the Whisper build. yt-dlp is cloned at its newest release. A new step,
  `install_somnium_models`, offers the CLIP + Whisper packs once in a terminal; the answer is remembered, and
  `--with-models` / `--without-models` answer it up front. It uses the new `python -m chrysa.somnium.models
  --install|--status`. The header documents the one-line install and the automatic updates.
  `./run.sh --setup-only --skip-system-deps --without-models` completed here. shellcheck is not installed and was not run.
- Tests: updater +7 (dry run blocked, requirements, five yt-dlp cases against real throwaway repos), UI +4 (offer →
  install → restart, decline, Veil notification, restart command), Veil +2 (orb, rows). A real bug was found
  and fixed: the prompt's "Update" was ignored while the check's thread was still finishing.
- Full suite: **628 tests, 1 failure, 3 skipped, 375 s**. The failure was `test_skip_control.AppleControl.test_hidden_until_asked_and_gone_after_dismissal`: an animation sat at 0.98 instead of 1.0 when the check ran. That code was not touched and the test passed in the previous full run. The module passed alone 3/3 times, so it is timing-dependent under load.
- Not yet observed: the prompt and restart against the real GitHub repo (this checkout has uncommitted
  changes, so it reports BLOCKED), the notification on the live desktop, and run.sh on a fresh machine or Windows.

### Next

1. Run the full suite and `somnium-worker-tests`.
2. Render and inspect the grouped Collection and the header at 1280×720 and 1920×1080. Add the captures
   to `docs/signature-layout/`.
3. Delete the stray file and commit the branch in logical pieces (Somnium Phases 2–7 first, then
   Signature).
4. Phase 2–7 items that are still open: full-library dialogue latency and cue-to-VLC offset, full-library
   visual search quality, GPU inference and the Joker yield workflow on live hardware.

## JARVIS integration · 2026-12-15

JARVIS searches the local library and subtitles and uses the Chrysa bridge for playback control while the app is running. The MK.II handoff records live verification.

## Veil search: yt-dlp routes past blocked mirrors (Claude, 2026-12-16)

- `chrysa/unblock.py` (new) gives `bd.get` a second chance through yt-dlp's networking (`bd.rescue`, set by both
  Veil pages; the `bd.py` command line stays standard-library only). Anti-bot page / 403: browser impersonation
  (curl_cffi), then plus the Paste Link browser's cookies (`cf_clearance`), then the Paste Link proxy. DNS failure /
  connection reset: the Paste Link proxy, then a private Tor route over `socks5h` (started in the background on the
  first such failure, used from the next search on). 429, timeouts and server errors are left alone. The route that
  worked is remembered per host for the session; `geoproxy.running()` was added.
- Tests: `test_sources.Unblock` +11, `Failures` now pins `bd.rescue = None`. Sources, linkdl and Veil UI suites:
  169 tests OK.
- Live (this machine): impersonated fetch of 1337x.la works. 1337x.to is DNS-blocked here, and Tor stalls at
  "Bootstrapped 10%" on this network (Tor itself is blocked), so the Tor route could not be proven live; it needs
  bridges or the user's proxy. A real Cloudflare challenge was not available to test against (none were served).

### Follow-up: DNS-over-HTTPS, fingerprint rotation, zero-config cookies (Claude, 2026-12-16)

Rule from the user: Veil must do all recovery by itself; the user only types a search or pastes a link.

- `chrysa/doh.py` (new): wraps `socket.getaddrinfo`; only names the system cannot resolve go to DoH (1.1.1.1,
  8.8.8.8, 9.9.9.9 by IP), cached for their TTL, and pinned into curl_cffi requests via `CURLOPT_RESOLVE`.
  Installed by `unblock.install()`, so it covers search and Paste Link in-process.
- `ytdlp.TARGETS` + `impersonate_targets()/target_worked()`: yt-dlp's default (newest Chrome, post-quantum hello)
  hangs on this network; chrome-116 / safari-18.0 / chrome-110 work. Search tries them in turn, Paste Link gets a
  new `impersonate_alt` step after an impersonation hang/reset, and the one that worked goes first everywhere.
- `ytdlp.detect_browser()`: most recently used browser's cookie store. Used when the Paste Link browser setting is
  empty, by both search (Cloudflare cookies) and Paste Link (sign-ins).
- `bd.py` bug fixed: `TIMEOUT = 15` was overwritten by the failure kind `TIMEOUT = "timeout"`, so `get()` without
  an explicit timeout passed a string to urlopen. Now `FETCH_TIMEOUT`.
- YTS hosts: `movies-api.accel.li` (the API's announced new base) first; yts.mx is NXDOMAIN; yts.rs dropped (a
  clone with another JSON layout). YTS search 3.0 s -> 0.9 s.
- Live here: DoH resolves 1337x.to, but the ISP then resets the TLS connection (SNI block; ECH did not help), and Tor
  stalls at 10% — so 1337x.to needs a tunnel. 1337x via 1337x.la is fine. Cloudflare WARP is installed but off.
- Tests: sources 45 OK, linkdl +3; 231 tests across sources/linkdl/Veil UI/smoke/updater OK.

### Follow-up: Tor bridges, automatic (Claude, 2026-12-16)

- WARP tested live with the user's permission (proxy mode, both WireGuard and MASQUE): never connected — the ISP
  blocks it. Settings restored to `WarpWithDnsOverHttps` / WireGuard / disconnected. Not used by Chrysa.
- User installed `snowflake-client` and `obfs4proxy`. `geoproxy.proxy_for` now tries plain Tor, then obfs4, then
  Snowflake (only those installed), each abandoned when bootstrap makes no progress for `STALL_SECONDS`. The way
  that worked is stored in `~/.cache/chrysa/tor.json` and tried first; once a bridge was needed, plain Tor goes last.
  Bridge lines: Tor Browser's built-ins from `bridges.torproject.org/moat/circumvention/builtin` (refreshed weekly,
  validated), with a shipped copy as fallback. `running()` no longer waits behind a start (separate start lock).
- Live here: plain Tor stalls at 10%; obfs4 and Snowflake both bootstrap (41–60 s, ~90 s including the plain stall
  the first time). Through Tor, 1337x.to serves a Cloudflare challenge (403), so it stays out of reach; the route
  matters for geo-blocked Paste Link videos.
- Tests: linkdl TorRoute +6 (real Tor test now passes via bridges in ~38 s). Pre-existing, not from this work:
  `test_apple_paste_link` / `test_apple_download_mode` segfault in PyQt teardown at interpreter exit after all tests
  pass (reproduced on a clean HEAD worktree, 3 of 4 runs).

## Somnium ▸ Posters (Claude, 2026-12-22)

- **Where.** A *Posters* button in the Somnium header (next to the analysis settings), *Posters* on a title's frame
  sheet, *Create Posters…* in a title's context menu, and *Create Poster from This Scene* in Scene Explorer's
  context menu (opens Posters with the scene preselected and starts at once). `ui_apple/somnium_posters.py`
  (`PosterView`, `PosterGallery`, `PosterPreview`, `PosterJob`, `ExportJob`); wired in `somnium_page.py`.
- **Engine** `somnium/poster_studio.py`: scout (Somnium's timeline thumbnails + chosen frames, capped at 480, scored
  at their small size; else shot midpoints; scenes sample ±12 s at shot midpoints and every 0.75 s) → verify
  (64 decodes at 512 px from the original: re-blur sharpness relative to the title, transitions from the shots table,
  burned-in text bands, crushed/clipped exposure, readable structure after lifting shadows; Cinematic DNA brightness
  sets the dark floor) → frame (vectorised search over every 2:3 or 16:9 window at three scales: subject retention,
  edge clipping, placement, subject size, balance, a quiet type zone) → rank (light, colour, clarity, clean
  background, single dominant subject, depth; optional CLIP crop embeddings + a small prompt-based appeal z-score when
  the CLIP pack is installed; text prompts cached as `clip-v1/poster-prompts-v1.npy`) → refine to the sharpest
  instant within the shot → greedy variety (same shot, look, CLIP similarity) → decode the picks at full resolution.
  Saliency is a boundary-contrast prior × fine detail × mild centre bias, with flat near-white light sources damped.
  Selective: when ≥3 picks score ≥ 0.76 weaker ones are dropped; fewer than 3 → the best available plus a note and
  *Scan More* / *Choose a Scene*. Spoiler protection limits whole-title scans of unfinished titles.
- **Art** `somnium/poster_art.py`: headline in the open zone, restrained billing, or text-free; placement verified
  against the crop's own saliency/detail (padded), colour light/dark tinted from the palette with contrast checked
  against the real background. Cormorant Garamond for most frames, tracked Inter capitals for hard-lit low-colour ones.
  Export decodes the crop from the original with Lanczos at the chosen size and sets the type at that size
  (PNG/JPEG). Sizes are labelled native / upscaled N× / downscaled. Library covers are never written.
- **Resources.** CPU only (no GPU lease needed); ffmpeg at nice 10 + idle I/O; 3 decoders, 1 while Chrysa plays.
  Cancel at any point. A full title takes ~30–50 s here.
- **Verified** on Heat (action/landscape, indexed), Blade Runner 2049 (dark; no index → shot-free path), The Proposal
  (dialogue-heavy, indexed), When Harry Met Sally (damaged file: 31 of 64 frames undecodable, picks from the intact
  part; a scene inside the damaged part reports the damage). Contact sheets compared picks with next-best, lowest
  passing and rejected frames; exports inspected at 1000×1500 and 1920×1080. Fixes made from that review:
  boundary-prior saliency (crops missed faces), relative subject retention in crop scoring, emitter damping,
  rebalanced image strength (clutter, dominance), zone calibration (everything had become billing), padded overlap.
- Tests: `tests/test_poster_studio.py` (14: judging, crop, variety, sizes, art direction, pipeline on a generated
  video incl. cancel and an unreadable file, Posters view generate → preview → save, Scene Explorer → Posters).
- **Known limits.** No face or object knowledge by design, so a light source or a bright texture can still win a
  crop (seen once on Blade Runner: a wall lamp). Posters from 2.39:1 1080p sources are ~534×800 native; larger sizes
  are honest upscales. The CLIP appeal signal favours people over abstract silhouettes, so it is weighted lightly.

## Player bars and Skip Intro (Claude, 2026-12-25)

- **Bars** (`ui_apple/player.py`): flush with the window. Back button and title in the top left corner, the transport
  across the full bottom edge (was a centred 1320 px floating panel that covered subtitles). No border or radius.
- **Skip Intro** missing for Jujutsu Kaisen E1–13: a season with two openings. The final whole-season judgement chained
  both openings and unrelated score into one 24-episode cluster (any snippet *inside* the opening linked them), rejected
  it, and overwrote the good results. `intro._same_piece` now also needs comparable lengths; `_main_place` stops a theme
  repeated over the credits from stretching the interval across the story; finds in the closing credits are ignored.
- `intro.FEATURES` (cached audio) is now versioned apart from `intro.ALGORITHM` (results): results are redone once
  without decoding again. Checked on a copy of the library: Jujutsu Kaisen 24/24, Friends S9 0→23,
  Friends S10 16→17; S7E24 loses a wrong window over its credits.
- Detection used to run only after a scan, and nothing is scanned at start-up (deliberate, 727e88a), so the new results
  never arrived by just opening Chrysa. `MainWindow` now queues `intros.queue_missing` at launch (no scan). A download
  admitted while a scan runs now always queues another scan. Checked with the real window on a copy of the library:
  the button appears during playback, skips, and matches E1, 7, 13, 14 and 24.
- Released as **1.1.0** (2026-12-26). The version had stayed at 1.0.0 since the start, and a ZIP copy compares only the
  version (`_check_copy`), so those copies were never told about an update. Raise `chrysa/__init__.py` with every release.
