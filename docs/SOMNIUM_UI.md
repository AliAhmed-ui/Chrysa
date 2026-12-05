# Somnium — interface

All of this is in `chrysa/ui_apple` (the active design). The legacy `chrysa/ui` is untouched.

## The destination control

`DestinationControl` (`ui_apple/toggle.py`) extends the existing two-way segmented control's visual
language to any number of segments. It has the same 32 px track, the same tint (`TEXT` at 9 %), the same
radii (`RADIUS_S + 2` outside, −2 for the thumb), the same thumb colours (`#636366` dark / white light)
and the same type (`bodyEmphasis`, 14 px semibold).

* Equal segment widths: the widest label + 18 px each side. With *SOMNIUM* that makes the whole control
  ~330 px.
* All-caps labels get +0.6 px tracking (capitals read cramped at default spacing). The text itself is
  exactly `SOMNIUM`, `Veil`, `Chrysa`.
* The thumb glides with OutCubic. Duration grows with distance (170 ms + 70 ms per segment, max 300 ms),
  so one-step and two-step moves feel like the same speed. It always starts from wherever the thumb is,
  so a click mid-slide simply turns it around. Re-selecting the destination it is already heading to
  does nothing.
* Each label cross-fades from muted to full text colour as the thumb arrives under it, instead of
  snapping when the selection changes.
* Hover tints the segment under the pointer (5 %) and lifts its label. Press tints it 9 %, or sinks the
  thumb by 1 px if you press the selected segment. It responds on press, like the original.
* Keyboard: Left/Right, Home/End, Space/Enter cycles. The focus ring appears only for keyboard focus.
* Shortcuts: `Ctrl+1` SOMNIUM, `Ctrl+2` Veil, `Ctrl+3` Chrysa (not during playback); `Ctrl+D` still
  flips Veil ↔ Chrysa.

## SOMNIUM

A screening room: a dark canvas in every theme (the theme's own background deepened by 55 % in dark
themes, `#101012` in light ones), white type at measured opacities, the app's own buttons. No gradients
as decoration, no glow, no badges, no "AI" vocabulary. Colour comes from the frames.

### Overview

* **Hero.** Full-bleed, 62 % of the height (380–640 px). It shows the most appealing spoiler-safe frame
  of up to five titles (at most one per show), using the 1920 px rendering when available, cross-fading
  every 9 s (700 ms, InOutSine). The grade darkens the left side under the type, the top under the status
  line, and the bottom into the canvas so the hero dissolves into the page. Type: kicker *FROM YOUR
  ARCHIVE* (11 px bold, 1.6 px tracking), title 44 px bold (shrinks to fit half the width), then
  `S1:E3 · Title · 12:34` or `Movie · 2006 · 1:21:24`. Actions: **Play from 1:21:24** (the app's
  primary pill) and **Open in Chrysa** (the existing ghost button). The status line (top left) and
  *Analysis Settings* (top right) sit quietly in the hero's crown. The timer stops while the page is
  hidden, so nothing repaints behind other destinations.
* **Recently studied.** A contact sheet of titles, the best spoiler-safe frame of each, with the title
  and a detail line under it. Click opens the title's sheet; right-click offers *Show Frames*, *Open in
  Chrysa* and *Analyse Again*.
* **Moments.** A tight contact sheet (6 px gutters) of the best frames across the library: at most 2 per
  title and 3 per show, 30 in all. Title and timecode fade in on hover. Click plays from that moment;
  right-click offers *Play from…*, *Show All Frames of This Title*, *Open in Chrysa*.

### A title's sheet

Back (`SOMNIUM`, Esc / Alt+←), kicker (`MOVIE · 2006 · 2H 31M`), title, an honest line about how the
frames were chosen ("12 frames chosen from 36 moments sampled across the film"), **Play/Resume** and
**Open in Chrysa**. Frames appear in order with their timecode (tabular digits) and their measured palette
as a 3 px hairline under each. If spoiler protection hides any, one quiet line says how many, with *Show
All Frames*.

### States

| State | Shows |
| --- | --- |
| off | *Somnium is off*. Chrysa and Veil are unaffected. **Turn On Somnium** |
| library empty | *Nothing to study yet*. **Go to Chrysa**, **Go to Veil** |
| engine not built | *Somnium cannot start yet*, with the reason. **Build Analysis Engine** (when CMake and a compiler exist), *Analysis Settings* |
| studying, nothing finished | *Somnium is studying your library*, a hairline of real progress ("3 of 54 titles studied · 1 could not be read"), or the hold reason ("Paused while you watch") |
| frames available | the overview; while work remains, the hero's status line says what is happening |

No placeholder content is shown in any state: an empty section is hidden, not filled.

### Painting and performance

* `ContactSheet` and `SomniumHero` are custom-painted. Images load asynchronously through the app's
  shared `ImageLoader` (3 threads, LRU cache) at coarse request sizes (40 px / 240 px steps), so a window
  resize reuses decoded images.
* The contact sheet paints only cells that intersect the exposed rectangle, and hover repaints only the
  two affected cells. It is a single widget, not one widget per frame.
* Hover fades take 140 ms. The hero's cross-fade is opacity only, with no scaling ("Ken Burns" was left
  out on purpose: it would repaint a full-width image at 60–180 Hz on an otherwise idle page).

## Settings ▸ Somnium

From *More ▸ Somnium Settings…* or *Analysis Settings* on the destination: the on/off switch, background
analysis mode (with an explanation of each), spoiler protection, the analysis queue (state and the
reason for failures; *Analyse Again*, *Analyse Everything Again*), storage used and *Clear Somnium
Cache…*, and the engine (installed path, running version and pid, HDR tone-mapping availability,
database path, *Build Analysis Engine*). Model, GPU, transcription and preview settings are not shown
because those features do not exist yet.

## Cross-destination behaviour

* Playing from SOMNIUM uses Chrysa's player with a start time (`PlayerPage.play(..., start_at=)`, which
  flashes "Playing from 1:21:24"). Closing the player returns to SOMNIUM with its scroll and open sheet
  intact. Progress is saved as for any playback.
* *Open in Chrysa* switches destination and opens the existing movie or show page (an episode opens its
  show).
* Not yet: entry points from Chrysa's detail pages into SOMNIUM (Explore Scenes, Find Similar…). They
  arrive with the features they open (Phase 2+).
