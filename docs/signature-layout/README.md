# Signature structural redesign

The before images capture the first Signature build. The after images capture the new layout with the same local library, viewport and Signature typography. The running application was exercised through XWayland on Ubuntu GNOME Wayland. The maximized client measured 1920×960 on the 1920×1080 display. The 1920×1080 collection images used the actual Qt widgets with the offscreen backend.

## Before and after

| View | Previous | Structural redesign |
| --- | --- | --- |
| Chrysa on the desktop | [Before](before/live-maximized-chrysa.jpg) | [After](after/live-maximized-chrysa.jpg) |
| Windowed Chrysa | [Before](before/live-windowed-chrysa.jpg) | [After](after/live-windowed-chrysa.jpg) |
| Film collection | [Before](before/1920x1080-movies.jpg) | [After](after/1920x1080-movies.jpg) |
| Veil on the desktop | [Before](before/live-maximized-veil.jpg) | [After](after/live-maximized-veil.jpg) |
| Veil with release results | [Before](before/1280x720-veil-results.jpg) | [After](after/1280x720-veil-results.jpg) |
| Somnium on the desktop | [Before](before/live-maximized-somnium.jpg) | [After](after/live-maximized-somnium.jpg) |

[Stacked Chrysa comparison](chrysa-comparison.jpg)

## What changed in the rendered interface

The previous sidebar, boxed image and six visible resume thumbnails gave browsing a narrow, dense, management-oriented layout. The library now starts under the header with artwork opening directly into the page. A directional grade supports the synopsis and actions. The feature uses existing spoiler-safe Somnium frame appeal scores where available. The selection falls back to wide metadata art, local stills and cover images.

The first iteration had an artwork seam and left the resume captions below a 720 px window. The revised stage extends the grade across the full canvas and uses a shallower height. Four full resume compositions fit across the 1920 px view. Below them, six columns of portrait covers fit at 1920 px. The one collection filters to All, Films or Series. Thin progress and focus cues stay visible when needed. Details actions leave the tile when keyboard focus leaves.

Veil puts its search entry and mode control across from the editorial heading. Result inspection keeps the existing release diagnostics and scroll behavior. The screenshot with results uses a deterministic local presentation fixture. Somnium opens on recently studied titles and a reference monitor. The scene, subtitle and timeline workflows stay available through their existing entry points.

## Live interaction captures

- [Expandable search](after/1280x720-header-search.jpg), [activity popover](after/1280x720-activity.jpg) and [Library Management menu](after/1280x720-library-management.jpg)
- [Films](after/1280x720-film-collection.jpg), [Series](after/1280x720-series-collection.jpg) and [keyboard focus on a cover](after/live-collection-focus.jpg)
- [Featured slide changed with arrow keys](after/1280x720-featured-next.jpg) and [Somnium title sheet](after/live-somnium-title.jpg)

The live checks used disposable database copies. The normal launcher was used for the final inspection window. Captures validate geometry and interaction, while compositor frame pacing and Windows rendering remain unverified.


## Observed timing

With a copied library at 1920×1080, the earlier and redesigned layouts each used 0.01% of one CPU core in a 2.5-second offscreen idle sample. Across 15 destination switches, median dispatch and first Qt event-pass time went from 21.1 ms to 15.4 ms. The maxima were 37.5 ms and 37.4 ms. These are Qt and process-level samples. Display frame pacing and RTX-specific GPU load were outside the measurement.

## Regression and inspection launch

The full regression run discovered 602 tests with 3 skips and zero failures. The final focused
UI suite passed 96 tests, including new regressions for invoking library shortcuts from the
header and hiding card actions when focus leaves. All 74 native worker checks passed. Live
interaction checks covered search and Escape, the activity popover, the Library Management menu,
film and series filtering, the featured slide and opening a Somnium title.

The inspection instance is maximized and focused on the user's desktop. Automatic update checks
are disabled for that session. MPRIS reported that the media-key service name was already in use.
