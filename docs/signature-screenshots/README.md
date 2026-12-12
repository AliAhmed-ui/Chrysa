# Signature visual QA

The before set uses the expanded Somnium working tree captured at the start of the redesign. The after set uses Signature. The capture sessions used scratch SQLite backups and existing local artwork. Veil result and download screenshots use deterministic presentation fixtures. They did not contact a source or start a download.

## Side by side

| Surface | Before | Signature |
| --- | --- | --- |
| Chrysa home | [1280×720](before/1280x720-chrysa.jpg) | [1280×720](after/1280x720-chrysa.jpg) |
| Movie posters | [2560×1440](before/2560x1440-movies.jpg) | [2560×1440](after/2560x1440-movies.jpg) |
| Film details | [1920×1080](before/1920x1080-movie.jpg) | [1920×1080](after/1920x1080-movie.jpg) |
| Series and episodes | [1280×720](before/1280x720-series.jpg) | [1280×720](after/1280x720-series.jpg) |
| Library search | [Before](before/1280x720-library-search.jpg) | [After](after/1280x720-library-search.jpg) |
| Empty library | [Before](before/1280x720-empty-library.jpg) | [After](after/1280x720-empty-library.jpg) |
| Veil landing | [Before](before/1280x720-veil.jpg) | [After](after/1280x720-veil.jpg) |
| Release results | [Before](before/1280x720-veil-results.jpg) | [After](after/1280x720-veil-results.jpg) |
| Download progress | [Before](before/1280x720-veil-download.jpg) | [After](after/1280x720-veil-download.jpg) |
| Paste Link | [Before](before/1280x720-paste-link.jpg) | [After](after/1280x720-paste-link.jpg) |
| Somnium overview | [Before](before/1280x720-somnium.jpg) | [After](after/1280x720-somnium.jpg) |
| Scene Explorer | [Before](before/1280x720-scene-explorer.jpg) | [After](after/1280x720-scene-explorer.jpg) |
| Dialogue | [Before](before/1280x720-dialogue.jpg) | [After](after/1280x720-dialogue.jpg) |
| Visual search | [Before](before/1280x720-visual-search.jpg) | [After](after/1280x720-visual-search.jpg) |
| Cinematic DNA | [Before](before/1280x720-cinematic-dna.jpg) | [After](after/1280x720-cinematic-dna.jpg) |
| Silent preview | [Before](before/1280x720-silent-preview.jpg) | [After](after/1280x720-silent-preview.jpg) |
| Favourite moments | [Before](before/1280x720-favourite-moments.jpg) | [After](after/1280x720-favourite-moments.jpg) |
| Curator | [Before](before/1280x720-curator.jpg) | [After](after/1280x720-curator.jpg) |
| Analysis settings | [Before](before/1280x720-somnium-settings.jpg) | [After](after/1280x720-somnium-settings.jpg) |
| Watch analytics | [Before](before/1280x720-analytics.jpg) | [After](after/1280x720-analytics.jpg) |
| Library context menu | [Before](before/1280x720-library-context-menu.jpg) | [After](after/1280x720-library-context-menu.jpg) |
| Source selector | [Before](before/1280x720-source-menu.jpg) | [After](after/1280x720-source-menu.jpg) |
| Library folders | [Before](before/1280x720-folders.jpg) | [After](after/1280x720-folders.jpg) |
| Fullscreen Qt player chrome | [Before](before/live-fullscreen-player.jpg) | [After](after/live-fullscreen-player.jpg) |
| Fullscreen libVLC frame | [Before](before/live-vlc-frame.png) | [After](after/live-vlc-frame.png) |

The [before](before/) and [after](after/) directories include each main destination, poster collection, detail page and Scene Explorer at 1280×720, 1920×1080 and 2560×1440. Those are Qt client-area pixel sizes captured with the offscreen backend. Additional live captures used XWayland on a 1920×1080 Ubuntu GNOME Wayland display, where the compositor allocated a 1920×960 maximized client area. Fullscreen reached 1920×1080. Windowed and maximized transitions were exercised in the live session.

## Observations

- The featured stage fits Continue Watching on the first 1280×720 view. The responsive poster layout retains the 2:3 image ratio. Missing artwork uses a matte placeholder.
- Veil gives the active result a title, essential metadata and a download action. At the minimum 960×640 client size with a download visible, the expanded release report retains a 216 px minimum and the selection pane scrolls. Additional captures show the [release disclosure](after/1280x720-veil-release-details.jpg) and [Paste Link validation](after/1280x720-paste-link-error.jpg).
- Somnium’s title and scene sheets retain episode labels, time ranges and spoiler actions. Analysis preferences, [the queue](after/1280x720-analysis-queue.jpg) and [local models](after/1280x720-local-models.jpg) are reachable by tab. A real silent preview reached the playback state in XWayland.
- The live player reported playing in fullscreen and its control bars hid on idle. The window returned to windowed geometry. GNOME denied unattended compositor capture. Qt's fullscreen grab records the player chrome and a separate libVLC snapshot records the decoded film frame. A single image of the two layers together was unavailable.
- The 2560×1440 views were inspected through Qt. A physical 1440p display, Windows rendering, compositor frame rate, and a live optional-model install were outside this verification.

## Observed performance

One offscreen comparison used the same copied library at 1920×1080 with background analysis and media-key registration disabled in the capture harness. During a 2.5-second idle sample, process CPU went from 3.70% to 0.01% of one core. Across 15 destination changes, median time for dispatch and the first Qt event pass went from 34.4 ms to 19.0 ms. The maxima were 125.3 ms and 41.3 ms. These samples include synchronous view work and image capture during navigation. They do not measure frame pacing or display refresh.

Qt resolved Inter and Cormorant Garamond as the functional and display families. Measured contrast ratios were 16.55:1 for Ivory on Obsidian, 6.44:1 for muted text on Carbon, 11.09:1 for primary button text and 12.23:1 for Silver on Graphite.

## Regression

| Run | Result |
| --- | --- |
| Expanded Somnium baseline | 607 discovered, 2 skipped, 0 failures |
| Signature full Python suite | 602 discovered, 3 skipped, 0 failures |
| Latest Veil changes, focused suite | 55 passed |
| Rebuilt native Somnium worker | 74 checks passed |

Python ran under the project's virtual environment with Qt offscreen and the freshly built native
worker selected through `CHRYSA_SOMNIUM_WORKER`. Tests for the removed theme cycling and animated
wordmark were updated to cover Signature migration and static rendering. The three skips covered
live Tor reachability, the opt-in live source contract and the legacy reduced-motion test.

The real app was launched through `python -m chrysa` on XWayland. The saved appearance migrated
to `signature` and the compositor reported Chrysa as the focused maximized window. The session
suppressed the automatic update check while the redesign branch was being inspected. Its MPRIS
media-key service reported that the bus name was already owned at launch.
