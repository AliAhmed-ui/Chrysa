# Somnium — measured performance

All numbers were measured on the target laptop (Ryzen 5 5600H, 16 GB, RTX 3050 Ti 4 GB, NVMe, Ubuntu,
GNOME Wayland) on 2026-12-06, against the real library (read only; results written to a scratch copy of
the data directory). Nothing here is estimated unless it says so.

## Analysis (stages `probe` + `frames`)

Run: the library's movies (one excluded by choice) plus the first two episodes of each show, 30 items. Automatic
mode with the person treated as away, so 2 ffmpeg threads. Worker at nice 10 and idle I/O. Note: the
full regression suite was running at the same time for part of this, so these times are on the
pessimistic side.

| | |
| --- | --- |
| movie (12 frames from 36 candidates + 1920 px hero), median | **10.3 s** (6.2–14.0 s, n = 18) |
| episode (6 from 18 + hero), median | **6.1 s** (3.1–8.2 s, n = 10) |
| probe + fingerprint | 0.06–0.10 s per file |
| damaged file (1080p H.264, decodable only at the start) | 132 s → **62 s** after skipping exact-decode fallbacks once a file is evidently damaged; 6 frames kept |
| unreadable file (2160p HEVC, incomplete download with a zero-filled header) | fails at probe in < 0.2 s, set aside |
| 30 items in all | 377 s wall; 29 completed, 1 could not be read |
| CPU while working | 1.31 cores on average (worker + ffmpeg + coordinator) |
| worker peak RSS | **8.9 MB** (ffmpeg children are short-lived single-frame decodes) |
| GPU / VRAM | none used |
| storage | **16.5 MB of frames for 29 titles** (~570 KB per title, hero included); `somnium.db` 272 KB |

Projected for the whole library (281 episodes, 20 movies): about 281 × 6.1 + 20 × 10.3 s, roughly **31
minutes of analysis**. Automatic mode spreads that over idle and quiet time, and it never runs while
something plays. Frames: about 170 MB.

Earlier single-title runs (2026-12-06, worker driven directly): a 2 h 31 m 1080p H.264 film 8.0 s; a
45 min 1080p HEVC 10-bit episode 10.4 s. A clean build of the worker takes 8.9 s (2 jobs,
346 MB peak) and produces a 387 KB binary.

## Background cost when idle

| | |
| --- | --- |
| coordinator thread, nothing to do, 60 s | 0.178 s CPU = **0.30 % of one core**; no worker process exists |
| one resource snapshot (CPU, memory, power, temperature, idle time) | **0.5 ms**, every 2 s |

The snapshot first took 53 ms. Reading `/sys/class/power_supply/ACAD/online` evaluates an ACPI method
(~60 ms on this laptop). The probe now reads supply types once, takes the AC state from the battery's
`status` (~0.1 ms), falls back to the adapter only when that is ambiguous, and re-reads power every 10 s.

## Interface (offscreen renderer, 1920×1048, real data: 258 frames, 27 studied titles)

| | median | max |
| --- | --- | --- |
| switch to SOMNIUM (incl. the still for the fade + synchronous repaint) | 22.3 ms | 78.2 ms (first) |
| switch to Veil | 11.6 ms | 17.3 ms |
| switch to Chrysa | 19.1 ms | 19.6 ms |
| SOMNIUM reload (database reads + filling hero, titles, moments) | 7.2 ms | 8.6 ms |
| SOMNIUM full repaint, images cached | 4.9 ms | 6.0 ms |
| the store reads behind it (`best_frames(400)` + `studied(12)`) | 2.8 ms | — |
| window construction, all three destinations | 230 ms | — |
| Chrysa process max RSS with SOMNIUM open | 173 MB | — |

A switch costs one frame or two at 60 Hz, and the fade after it is opacity-only. These are offscreen
(software raster) timings. **On-screen frame pacing at 180 Hz was not measured**: GNOME on Wayland does
not allow unattended capture of the live window. That remains to be checked by eye or with a frame-time
overlay on the real display.

## Not yet measured

* Playback responsiveness *during* analysis. By design analysis pauses the moment playback starts (and
  the worker exits after 60 s), so the two never overlap. That is tested (`test_playback_pauses…`), not
  timed.
* Thermal behaviour over a full-library run.
* Anything GPU or model related (none exists in Phase 1).
