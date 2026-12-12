# Chrysa Signature

Signature is the active PyQt6 desktop interface. The three destinations share the same shell, controls and type system. Chrysa uses warmer surfaces and prioritizes local artwork. Veil presents discovery and acquisition as a compact catalogue. Somnium uses a cooler graphite canvas for frames, timestamps and analysis.

## Materials

| Token | Value | Use |
| --- | --- | --- |
| Obsidian | `#0C0B0A` | Window and page canvas |
| Carbon | `#191715` | Raised surfaces, fields and featured stage |
| Ivory | `#F0EBE1` | Primary text and icons |
| Champagne | `#D4C0A0` | Primary actions, focus, selected destination and playback progress |
| Bronze | `#82796C` | Secondary decorative accent and non-text meters |
| Separator | `#302C26` | Warm hairlines and borders |
| Muted text | `#A39A8E` | Captions and secondary information on warm surfaces |
| Graphite | `#111214` | Somnium canvas |
| Silver | `#CED1D5` | Somnium text and selection |
| Success, warning, error | `#A6C3AE`, `#DEB886`, `#E5A29A` | Status with plain-language labels |

[themes.py](chrysa/ui_apple/themes.py) defines the material palette. [theme.py](chrysa/ui_apple/theme.py) defines semantic states, the type ramp, spacing, corner radii, timings and Qt styling. Bronze is decorative. Use the readable muted and dim text roles for labels. The palette regression test enforces 4.5:1 for muted text on Obsidian and Carbon. Photography receives localized contrast grades. The application canvas uses solid materials with no grain pass.

## Type and geometry

Cormorant Garamond is for the wordmark, title sequences, section headings and selected editorial text such as dialogue. Inter is for navigation, captions, buttons, metadata and numeric information. Functional body text is 14 px, with 13 px for secondary controls and 11–12 px for compact captions. Display roles are 32 and 44 px, with adaptive sizes on artwork stages. Font binaries and redistribution terms are in [assets/fonts](assets/fonts). Qt registers them from paths relative to the application, with installed font fallbacks.

Base spacing follows a four-pixel grid. The library composition and shared header use a 64 px editorial gutter. The detail pages retain a 40 px gutter. The shared radii are 5 px for controls, 8 px for surfaces and 12 px for large elements. Keep the main on-screen primary action distinct. Use the existing vector icons from [icons.py](chrysa/ui_apple/icons.py), with an accessible name for icon-only controls.

## Destinations

| Destination | Composition |
| --- | --- |
| Chrysa | A borderless feature stage blends into the page. Continue Watching is a responsive 2:3 poster shelf; episodes show their series’ poster, and Veil downloads fetch posters when they start and when they land. The Collection groups 2:3 covers under Shows, Movies and Others in that order. Real posters take precedence, with editorial covers made from local artwork or frames when posters are missing. Film and series details retain their playback and exploration actions. |
| Veil | The catalogue masthead places Search and Paste Link across from the title, above the result list and release inspection. Ranked order is the default. Title A–Z changes display order only. The selection pane exposes a primary download action and an expandable release report. Source switches and download folder controls remain available. |
| Somnium | A recently studied contact sheet sits alongside a compact reference monitor, above the archive’s moments. Scene and dialogue views keep their own working layouts. Thumbnails are lazy-loaded. Scene rows retain time ranges, dialogue cues and spoiler controls. Use Tab to enter a contact sheet, arrow keys to move, Enter to open or play, and Shift+F10 for the context menu. Technical preferences, queue and model controls have separate settings tabs. |
| Playback | The bottom transport and title strip slide in upon activity. A fine playhead, timeline previews, audio and subtitle menus, next episode and fullscreen actions remain connected to the same player. The controls hide while playback continues. |

The shared header centres the three destinations on an animated Champagne underline. Search, activity and settings occupy the right side. The Chrysa header offers Library tools for fetching details and subtitles, folder management, rescanning and Watch Analytics. These actions are also available through Settings. Search expands in place in Chrysa and focuses the corresponding entry in Veil or Somnium.

## Components and motion

[signature.py](chrysa/ui_apple/signature.py) supplies editorial headings, rules and keyboard-operable disclosure. Qt styling supplies inputs, focus, menus, dialogs, tab bars, lists, scrollbars, buttons, tooltips and progress. [widgets.py](chrysa/ui_apple/widgets.py) supplies painted artwork cards, play controls and horizontal shelves. [toggle.py](chrysa/ui_apple/toggle.py) supplies switches and the three-position destination control.

Hover is roughly 150 ms, component motion 220 ms, destination and detail transitions 340 ms and artwork fades 440 ms. Navigation animates the active indicator from its current position. Page fades use a single captured Qt layer. Playback animates native widget positions so the controls stay above the libVLC surface. The GNOME and Windows animation preferences and `CHRYSA_REDUCE_MOTION=1` enable reduced motion. Automatic artwork rotation stops under reduced motion and when the destination is hidden. The Chrysa feature stops rotating when it is scrolled out of view.

On first Signature launch, an existing `ui.theme` value is migrated to `signature`. The migration touches that key. Analysis and playback preferences continue to use their existing keys.

## Verification

See the [structural redesign comparison](docs/signature-layout/README.md), [first Signature capture archive](docs/signature-screenshots/README.md) and [project progress](progress.md).
