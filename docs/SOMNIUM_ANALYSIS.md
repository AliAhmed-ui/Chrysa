# Somnium — analysis algorithms

What each implemented stage measures, how it decides, and its thresholds. Everything here is
**directly measured from pixels or container metadata**. No model, and nothing inferred about meaning.
Stages not listed here are not implemented yet (see `progress.md`).

## Stage `probe` (version 1)

* `ffprobe -show_format -show_streams -show_chapters` on `file:<path>` (argv, never a shell). Recorded:
  duration, container, main video stream (attached cover pictures are skipped), coded and *display*
  aspect (sample aspect applied), frame rate, codec, pixel format, colour transfer, and HDR (PQ
  `smpte2084` or HLG `arib-std-b67`). It also records every audio and subtitle stream (codec, language,
  title, default/forced) and the chapters.
* Subtitle streams are classed as **text** (subrip, ass/ssa, webvtt, mov_text…) or **pictures** (PGS,
  VobSub, DVB), for Phase 2's dialogue index. Picture subtitles need OCR and are out of scope until then.
* **Fingerprint v1**: `SHA-256("somnium-fp-1\0" ‖ size as u64 LE ‖ 16 × 64 KiB samples)`. The samples
  are evenly spaced from offset 0 to `size − 64 KiB`; files under 1 MiB are hashed whole. Reported as
  `s1-` + the first 32 hex digits (128 bits). Cost is ~1 MiB of reading per file whatever its size.
  It is the same file if and only if the fingerprint matches; a different encode is different content.
  Python reproduces it from this description and the test suite checks them against each other.

## Stage `frames` (version 1): representative frames and thumbnails

1. **Candidates.** `candidates` positions evenly spread over 4 %–92 % of the runtime, skipping studio
   logos and end credits. Defaults: movies 12 kept from 36 candidates, episodes 6 from 18, other videos 4
   from 12.
2. **Keyframe decoding.** Each candidate is decoded with `-skip_frame nokey -ss T`: the first *keyframe*
   at or after T, one decoded picture instead of a whole GOP. Encoders place keyframes at scene cuts, so
   these are often clean shot starts. The actual time comes from `showinfo` (frame `n:0`; ffmpeg
   sometimes pushes a second frame through the graph, which must not be read). If a keyframe cannot be
   decoded, it falls back to an exact decode at T. Analysis is at 384 px width, scaled by display aspect.
   HDR sources are tone-mapped to SDR (zscale + Hable) when ffmpeg has those filters; otherwise they
   are decoded without.
3. **Measurements** (`metrics.cpp`), on the picture area only, after removing letterbox bars (rows with
   mean luma < 4.5 % and peak < 16 %):
   * luma — mean Rec.709 luma, 0–1
   * contrast — standard deviation of luma
   * sharpness — variance of the 4-neighbour Laplacian of luma (0–255 scale)
   * colourfulness — Hasler & Süsstrunk (2003), ÷ 255
   * warmth — mean (R − B) ÷ 255; positive is warm, negative cool
   * flat — share of pixels within ±4 % of the mean luma
   * content — share of the frame height that is picture, not bars
   * palette — 5 dominant colours by deterministic k-means (farthest-point seeding, ≤ 4096 samples, ≤ 10
     iterations), with their shares
   * signatures — a 4×4×4 RGB histogram and an 8×8 luma layout grid, used for de-duplication
4. **Quality gate** (`judge`). A candidate is rejected as:
   * black — content < 35 % of the height or luma < 0.07
   * blown — luma > 0.93
   * flat — contrast < 0.04 or flat > 0.8 (fades, title cards)
   * blurry — sharpness below max(8, 0.3 × the title's median sharpness). Relative, because grain, era
     and grading change what "sharp" means for each film.
5. **Appeal** (0–1) ranks the usable ones:
   `0.38·sharpness' + 0.24·contrast' + 0.20·colourfulness' + 0.18·exposure`, where each term is
   normalised and capped (`log1p(sharpness)/log1p(900)`, `contrast/0.24`, `colourfulness/0.32`,
   `1 − |luma − 0.42|/0.42`). It is a preference order, not a probability or a score anyone should read
   as quality. The UI never shows it.
6. **Selection.** Greedy by appeal. A frame is skipped if it is a near-duplicate of one already chosen
   (distance < 0.12, where distance = ½·histogram L1/2 + ½·min(1, 4·mean layout difference)). A first
   pass also keeps chosen frames at least `duration / (2.5 · count)` apart; a second pass fills up
   without the spacing rule. The result is sorted by time. If fewer frames are usable, fewer are kept:
   it never pads with rejected frames.
7. **Output.** Each chosen frame is decoded again at the same keyframe (seek to t − 10 ms, so float
   rounding cannot skip it) at 960 px with Lanczos. It is written as `f<ms>.jpg` (q 3) via a `.part` file
   and a rename, so a crash never leaves a half-written picture. The most appealing frame is also written
   at 1920 px as `h<ms>.jpg` for full-bleed use. Old `f`/`h` files of the asset that were not selected
   again are removed; nothing else in the folder is touched.
8. **Checkpoints** every 3 candidates: the cursor holds `version`, `total`, `next` and every measured
   candidate (with signatures). That is enough to resume and still select over all candidates. A cursor
   from another version or candidate count is ignored and the stage restarts.

### Verified behaviour

* On a synthetic clip that is black except 12–16 s, all black candidates are rejected and every stored
  frame is from 12–16 s and is not black (`test_black_frames_are_rejected`).
* Every stored JPEG is the frame at its reported time: its difference from the exact frame at *t* is
  under half its difference from *t* ± 1 s on a continuously zooming clip. Its Rec.709 luma matches the
  measured luma within 0.03 (`test_probe_frames_and_timestamps`). This test caught a real bug during
  development: reading the *last* `showinfo` line put every timestamp one keyframe late.
* An interrupted job resumes at candidate 4 of 12, not 1 (`test_cancel_then_resume_from_the_checkpoint`).

### Known limitations

* The keyframe of a candidate is, by construction, often the first frame of a shot. That makes clean
  frames, but sometimes not the shot's most telling moment. Phase 2 shot detection will let frames be
  chosen *within* shots.
* Appeal favours crisp, contrasty, colourful frames. Deliberately soft or monochrome films get fewer
  usable frames, which the relative blur floor mitigates but does not remove.
* No face, text or credits detection: a sharp, well-exposed title card can be chosen, and so can a frame
  with subtitles burned into the picture (seen on a real HDTV release).
* **Directional motion blur is not detected.** A whip pan keeps strong gradients across the streaks, so
  the Laplacian variance stays above the blur floor (seen on a real episode). Whole-frame gradient
  anisotropy was measured on the 258 frames from the real library as a possible test: the whip pan
  scored 0.098 (median 0.71), but blinds, wood slats and fluorescent tubes scored 0.04–0.15. A
  threshold would have rejected good frames, so none was added. A block-wise measure belongs with the
  per-shot frame choice in Phase 2.
* Spoilers. Frames span 4 %–92 % of the runtime. The UI's spoiler protection (below) hides later frames
  of unfinished titles; it is a heuristic and makes no claim to know what a spoiler is.

## Spoiler protection (UI)

With *Spoiler protection* on (default), frames of a title you have not finished come only from its first
35 %, or from before where you stopped if that is further in (`SomniumService.visible_until`). The hero
uses the 1920 px frame only when that frame qualifies; otherwise it uses the best qualifying 960 px one.
A title's sheet says how many later frames are hidden and offers to show them.


## Shot boundaries (stage `shots`, Phase 2)

**Method.** The film is decoded densely but tiny: 64x36 RGB at 6 samples per second, in segments of 240 s (4 s of
context decoded either side so a segment's edges are judged like its middle), one ffmpeg process per segment,
`-skip_loop_filter all`. Each sample becomes a 64-number feature: a 16-bin luma histogram and a 4x4 grid of mean
R, G, B. The distance between two samples is half the histogram L1 distance plus half the (tripled, clipped)
mean layout difference. Nothing is a model.

* **Hard cut**: a step that is a local peak, at least `0.20`, and at least 2.4x the median of the previous 12
  steps (so busy scenes need a bigger jump than quiet ones). A one-sample flash and its return are not cuts.
  A jump into or out of black is a cut like any other.
* **Fade**: a run of at least 3 near-black samples (97 % of pixels darker than 12 % luma) that was entered and left
  gradually; one boundary at its middle.
* **Dissolve**: a change of at least 0.30 across 1 s that is made of steps below the cut threshold, with a still
  picture on both sides. One boundary at its middle.
* Boundaries closer than 0.4 s keep the stronger one. Times are accurate to one sample (about 0.17 s).
* Each shot stores its mean feature quantised to 64 bytes (`shots.sig`) for grouping into sequences.
* Checkpoints after each segment carry the finished shots and the open shot's running sum, so a stopped job
  resumes at the next segment and produces the same answer (`test_shots_are_found_at_the_cuts_and_a_resume…`).

**Accuracy (measured).** 6 clips of 32 s were built from real library footage (4 films each, 4 s pieces, so the
joins are known exactly): 3 with hard cuts, 2 with 1 s dissolves (ffmpeg `xfade`), 1 with fades through black.
That is 42 known transitions.

| | found within ±0.5 s | |
| --- | --- | --- |
| hard cuts | 19 of 21 | 0.90 |
| dissolves | 13 of 14 | 0.93 |
| fades | 7 of 7 | 1.00 |
| all | 39 of 42 | **recall 0.93** |

Precision cannot be stated properly with this set: the 4 s pieces of real film contain cuts of their own that
are not labelled, so 36 "extra" detections are only a worst case (precision >= 0.52). Six of them were looked at
in a contact sheet: four were real cuts inside a source piece, two (an underwater shot, fast motion) were
uncertain. The misses were weak cuts between two similar dark pictures. This is **not** the hand-labelled
real-clip F1 the Phase 2 acceptance asks for; that still needs hand labelling of some real scenes.
Tried and rejected: `-skip_frame noref` decodes 25 % faster (17.5 s -> 13.2 s per 240 s of 1080p) but
lowered recall from 0.93 to 0.90 and added false cuts, so it is not used.

**Cost (measured, one thread, 1080p H.264).** Heat (1995), 2 h 50 min: 1995 shots (1817 cuts, 123 fades,
54 dissolves, mean 5.1 s), about 15.6 min of CPU, which is ~11x real time, peak RSS 116 MB (that run shared
the machine with an accidental duplicate of itself, so the wall time of 14.5 min is not a clean figure).
Across a 300-title library this is a long background job (days at one thread); the engine runs it behind the
existing resource policy, after the frames stage, and backlog titles are queued one at a time and only when
nothing newer waits.

**Limits.** No whip-pan or match-cut handling; dissolves shorter than ~0.7 s read as cuts and slow ones as
nothing; a fast montage may be under-segmented at 6 samples/s; HDR is compared untonemapped (fine for
changes, not for colour); a "shot" in black is possible between two cuts.

### Shot detection v2

The detector also compares normalised luminance patterns across adjacent samples. An isolated
texture change can identify a cut between two dark pictures with similar histograms. Sustained
changes are weighed as motion, which can suppress false boundaries during a fast pan. The updated
stage reruns independently of previously indexed dialogue and representative frames.

Four 12-second excerpts from two films and two episodes were labelled at six frames per second,
with one-to-one matches within 0.25 seconds. The revised version found five of five hard cuts and
reported one extra cut, for precision 0.83, recall 1.00 and F1 0.91. Version 1 found one cut with four
extra detections (F1 0.20) on the same clips. This set includes dark shots and a continuous shot
with whip pans. It was used to tune the detector and contains no labelled dissolves.

### Timeline thumbnails and visual sequences

The separate `timeline` stage decodes batches of up to 30 seconds using FFmpeg. It samples every two
seconds on shorter titles, increasing the interval to keep at most 1,500 samples. The worker
filters black, blown-out, flat and blurred images, writes 224 × 126 JPEGs and checkpoints completed
batches. The cache is keyed by content fingerprint and stage version. Timeline thumbnails use
the same HDR tone mapping as representative frames when FFmpeg provides the required filters.

The Scene Explorer groups neighbouring shots when their coarse colour and luminance signatures
are similar to the first shot. A dissolve, fade, time gap or group longer than 24 seconds starts a
new group. The best in-range thumbnail is chosen by measured image quality, with a small preference
for frames away from the edges. Cues and thumbnails beyond the spoiler limit are excluded.
Short shots may have no sampled picture.
