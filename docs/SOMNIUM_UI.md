# Somnium — interface

All of this is in `chrysa/ui_apple` (the active design). The legacy `chrysa/ui` is untouched.

## The destination control

The Signature shell uses three equal segments in the order SOMNIUM, Veil and Chrysa. An animated
Champagne hairline and changing text emphasis mark the active segment. Left and Right move between
segments, Home and End jump to either end, and Space or Enter advances. Ctrl+1 through Ctrl+3 open
the three destinations. Ctrl+D switches between Veil and Chrysa.

## Cinematic Atelier

Graphite and silver give Somnium a cooler canvas within the [Signature design system](../SIGNATURE_DESIGN_SYSTEM.md).
The command row holds the dialogue and visual scene search modes. Frames supply the rest of the colour.

### Overview

* **Reference monitor.** A compact study preview sits alongside the recent-title contact sheet.
  It uses the best available spoiler-safe archive frame, an editorial title and a timecode. **Play
  from** and **Open in Chrysa** keep the existing actions. Analysis settings sit beside the search
  controls. Rotation runs only while visible and stops under reduced motion.
* **Recently studied.** A contact sheet of titles, the best spoiler-safe frame of each, with the title
  and a detail line under it. Click opens the title's sheet. Tab and arrow keys navigate frames.
  Enter activates a frame, and Shift+F10 or right-click opens the context menu with *Show Frames*,
  *Open in Chrysa* and *Analyse Again*.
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

From *Settings ▸ Somnium Settings…* or *Analysis Settings* on the destination, the dialog groups controls under Preferences, Queue and storage, and Engine and models. These include the on/off switch, background
analysis mode (with an explanation of each), spoiler protection, the analysis queue (state and the
reason for failures; *Analyse Again*, *Analyse Everything Again*), storage used and *Clear Somnium
Cache…*, and the engine (installed path, running version and pid, HDR tone-mapping availability,
database path, *Build Analysis Engine*), explicit CPU model installation, preview duration and cache
budget, resume and replay lengths, CPU and idle thresholds, and local preference reset.

## Cross-destination behaviour

* Playing from SOMNIUM uses Chrysa's player with a start time (`PlayerPage.play(..., start_at=)`, which
  flashes "Playing from 1:21:24"). Closing the player returns to SOMNIUM with its scroll and open sheet
  intact. Progress is saved as for any playback.
* *Open in Chrysa* switches destination and opens the existing movie or show page (an episode opens its
  show).
* **Scene Explorer** opens from movie details, the film button on an episode row or a Somnium title
  sheet. It displays chronological visual sequences, with a switch for individual shots. Tiles show
  their time range, duration and a subtitle excerpt when available. Clicking a tile starts playback
  at its beginning. *Show Later Moments* overrides the spoiler limit for the current visit.
* Once a title's timeline has been indexed, scrubbing displays a cached image at or before the cursor.
  When no sample is nearby, the slider shows the target time.
