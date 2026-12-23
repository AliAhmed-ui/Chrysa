# Chrysa

An offline, open-source media center for the movies and TV shows already on your disk.
Signature desktop interface, embedded player (libVLC) and automatic resume. Your
library works entirely offline; the internet is used only in the situations listed
under [When Chrysa uses the internet](#when-chrysa-uses-the-internet).

![Chrysa](screenshot.png)

```
./run.sh
```

That one command installs what is missing, builds the Python environment, fetches
[yt-dlp](https://github.com/yt-dlp/yt-dlp) for Paste Link, adds **Chrysa** to your application
launcher and starts the app. Later launches take the
same path and start in a fraction of a second.

## When Chrysa uses the internet

Browsing, playing, resuming, local searching and scanning your library work offline. Chrysa goes online only:

1. **In Veil** (search, or Paste Link), and only after you press *Allow Internet Access*. When a site is blocked,
   Veil retries by itself: browser impersonation, your browser's cookies, DNS-over-HTTPS (only for names your
   system cannot resolve), your proxy, then Tor. Nothing to configure.
2. **When you press *Fetch Subtitles*** (subtitles are searched online and saved next to the video).
3. **When you press *Fetch Details*** (plots, ratings and artwork from TVMaze and Wikipedia;
   only titles are sent).
4. **Each time it opens, to check for updates** (a `git fetch` from GitHub for Chrysa and a tag listing
   for yt-dlp, see [Updating](#updating)), and **when a Veil download starts or finishes**, to fetch its
   poster from TVMaze or Wikipedia (only the title is sent). Switch the launch check off in
   *Settings ▸ Check for Updates at Launch*.
5. **When you install a local model** from *Settings ▸ Somnium Settings…*. The download contains model weights
   and runtime files. Visual search and transcription run offline after installation.

Nothing else is sent anywhere, and there are no accounts, API keys or analytics.

## Three destinations

The control at the top of the window has three parts:

| | |
| --- | --- |
| **SOMNIUM** | what Chrysa has learned about your films and episodes by studying them on this computer (below) |
| **Veil** | search and download: everything that used to be called *Browse* |
| **Chrysa** | your library and the player: everything that used to be called *Library* |

Chrysa still opens in Chrysa. `Ctrl+1`, `Ctrl+2`, `Ctrl+3` jump to each, and `Ctrl+D` flips between Veil
and Chrysa as before. Switching never restarts a download, a search, an analysis or the page you were on.

## SOMNIUM

SOMNIUM studies the videos already in your library, **locally**, and shows you your collection through
its pictures. Frame analysis and dialogue search work without downloading a model.

- **Frames that say something.** For every movie and episode, Somnium's analysis engine samples moments
  across the runtime (skipping logos and credits), measures each picture (exposure, contrast, sharpness,
  colour, letterbox bars) and rejects black, washed-out, faded and blurred ones. It keeps the best
  distinct few (12 for a film, 6 for an episode) and makes one full-screen-sized picture of the very best.
- **The destination.** A full-bleed hero of the best frames across your library, *Recently studied*
  titles, and *Moments*: click any frame to play the film from that second in Chrysa's player. A title
  opens its own contact sheet of frames in order, each with its palette and timecode.
- **Scene Explorer.** Open it from a movie, episode or Somnium title sheet to browse visual sequences
  or individual shots. Click a timestamped tile to play from its start. The player's timeline shows
  cached thumbnails while you scrub, once that title's timeline has been indexed.
- **Dialogue Search.** Search indexed text subtitles from Somnium and play from a matching line.
  Embedded and text sidecar subtitles are read on this computer.
- **Scene Search and transcription.** Optional CPU models add search by visual description and
  on-request generation of subtitles for titles without usable indexed text tracks. Generated tracks
  appear in the player and can be exported as SRT or WebVTT.
- **Discover and watch.** Movie and episode details can open Cinematic DNA, Find Similar, and silent
  previews. The Library can show Atmosphere and Tonight’s Selection shelves. In playback, **R** replays
  dialogue, **C** opens playback actions, and **Ctrl+M** saves a favourite moment.
- **Posters.** Open *Posters* in the Somnium header, on a title's sheet, from a title's context menu, or choose
  *Create Poster from This Scene* in Scene Explorer. Somnium looks through the whole film (or one scene) on this
  computer, rejects blurry, mid-transition, burned-in-text and badly exposed frames, finds the best 2:3 poster or
  16:9 wallpaper crop of each, and sets a headline in the open space (or leaves it text-free). Preview the
  gallery, then *Save…* as PNG or JPEG at a size you pick (labelled native, upscaled or downscaled); it is
  re-rendered from the original video. Your library covers are never overwritten. It uses the CPU only, runs at
  low priority and stops when you press Cancel. It needs no model; with the CLIP pack installed it also
  weighs how poster-like a crop looks.
- **Spoiler protection** (on by default): for anything you have not finished, frames come only from early
  on, or from before where you stopped. A title's sheet tells you how many are hidden.
- **It stays out of your way.** Analysis pauses the moment you start watching something, while the
  computer is busy, hot or low on memory, and on battery unless you are away. It never runs as a resident
  process: the engine starts when there is work and exits when there is none. Modes: *Automatic*
  (default), *Idle Only*, *Balanced*, *Performance*, *Paused*, in *Settings ▸ Somnium Settings…*, which also
  shows the queue, storage used, and lets you analyse again or clear everything Somnium made.
- **What arrives through Veil** is studied once it has passed validation and entered the library; files
  in quarantine never are. Renamed or moved files keep what was learned about them; two copies of one
  film are studied once.
- **The engine** (`native/somnium-worker`, C++23) is built by `./run.sh` when `cmake` and a C++ compiler
  are installed (`sudo apt install cmake ninja-build g++`; about 10 seconds). Without it, Chrysa and Veil
  work exactly as before and SOMNIUM offers to build it. It needs the same `ffmpeg` Chrysa already uses.

Implementation, measurements, and remaining validation are tracked in [`progress.md`](progress.md); the design is in
[`docs/`](docs/SOMNIUM_ARCHITECTURE.md).

## What it does

- **Understands download folders as they are.** Point it at `~/Videos` (the default)
  or any other folder and it sorts out:
  - movie folders with release tags — `Heat (1995) [1080p]`, `Tenet (2020) [1080p] [BluRay] [5.1] [YTS.MX]`
  - shows with season folders — `Friends/S01`, `BEEF/Season 2`, `season1`, `Specials`
  - season packs and loose files — `This.Is.Us.S01.COMPLETE.720p…/`, `ES_Project_Demo.mp4`

  Titles, years, seasons and episode numbers are parsed with
  [guessit](https://github.com/guessit-io/guessit). Samples, trailers, `.txt`/`.nfo`
  files and torrent-site adverts are ignored.
- **Home screen rows** — *Continue Watching* (anything between 2 % and 92 % watched,
  most recent first), *TV Shows* (one card per show), *Movies*, *Other Videos*.
  Tabs for TV Shows and Movies, a search box, and *Rescan Library*.
- **Show page** — banner with a play button that resumes the last episode you were
  watching, or starts the next one if you finished it; season selector; episode list
  with titles, running times, red progress bars and *Play* / *Resume* buttons.
- **Details and Fetch Details** — cards in Continue Watching, TV Shows and Movies have a
  *Details* button that opens the show page (with plot, rating and an episode summary
  under each title) or a movie page. *Fetch Details* in the sidebar looks up whatever is
  missing in the background and stores it locally, so the pages work offline afterwards.
  It needs internet access but no account or key: shows and episodes come from
  [TVMaze](https://www.tvmaze.com) (summaries, ratings, air dates, posters, stills) and
  movies from Wikipedia (the article's opening paragraph and poster). Only titles are sent.
- **Embedded player** — seek bar, ±10 s, volume, subtitle and audio track menus,
  fullscreen, *Next Episode*, and automatic play of the next episode when one ends.
  The control bars hide after three seconds without input.
- **Skip Intro** — Chrysa works out which recurring piece of audio in a season is its opening and where it sits
  in *each* episode, fully offline (`chrysa/intro.py`; needs `numpy` and `ffmpeg`). Every episode is decoded once
  (in the background, at low priority) to a compact spectrogram that is cached in the library database. Pairs of
  episodes are compared at every offset, so an opening can be at 0:30 or at 10:00, after a cold open or a recap, and
  have a different length in different episodes. Matches are clustered across the season and judged: the more
  episodes contain it the stronger the evidence, while credits music, a song that recurs in the middle of
  episodes and recap stings are told apart from an opening by their position and length. A season may have
  several variants (an opening that changes mid-season), and an episode without the intro simply has no button.
  Skip Intro appears only for an episode whose own window is known with enough confidence; when in doubt, nothing
  is shown. Episodes added later are matched against what was already learned and only re-judge the season if they
  match nothing. The button is a compact pill at the bottom right (scaled with the window, clear of the control
  bar and subtitles) that eases in and out; click it, or press **Enter** while it is showing. `CHRYSA_DEBUG=1`
  prints the `[INTRO]` log (also in `~/.local/share/chrysa/chrysa.log`): episodes analysed, candidate clusters,
  recurrence, per-episode windows and confidences.
- **Resume everywhere** — the position is written to SQLite every 3 seconds and
  immediately on pause or exit. Opening a partly watched item continues from that
  spot (*Start Over* is in the player and the right-click menu).
- **Watch log that follows you between systems** — on first launch Chrysa asks where to
  keep `chrysa-watch-log.json`, a small file recording which movie you stopped in and
  which episode of which season you left off at. Point both systems of a dual boot at
  the same folder and progress is merged silently after every scan (*Rescan Library*)
  (newest wins; entries are matched by title and season/episode, not file path).
  *Change log location* in the sidebar moves it.
- **Veil (Search & Download)** — the middle of the control at the top of the window (formerly *Browse*).
  Nothing touches the network until you press *Allow Internet Access*. The first time, Chrysa asks where to save downloads (*Change download
  folder* changes it). Only download what you have the right to.
  - **Search.** YTS, The Pirate Bay, 1337x, LimeTorrents, EZTV, Nyaa, SubsPlease and the Internet Archive
    are asked in parallel, each with its own timeout (`chrysa/bd.py` + `chrysa/sources.py`; `bd.py` also works
    alone: `python3 bd.py "query"`). A slow or broken site never blocks or hides the others. The line under
    the search box counts sources as they answer, then summarises: results, unique releases, high-quality
    matches, hidden unrelated/suspicious ones. Answers are cached for a few minutes.
  - **Paste Link.** The *Search | Paste Link* switch next to the title. Paste a video, audio or other
    supported media link and press Download; the file goes through the same quarantine, checks and
    download folder as a search result. The engine is the **local yt-dlp checkout** (`../yt-dlp` next to the
    Chrysa folder, or `CHRYSA_YTDLP_DIR`), imported by `chrysa/ytdlp.py`; no global `yt-dlp`, pip copy or
    online service is used, and the link is passed through yt-dlp's Python API, never through a shell.
    `./run.sh` clones yt-dlp's newest release there the first time if it is missing, and each time Chrysa
    opens it moves the checkout to yt-dlp's newest release in the background and shows **"Veil is Updated"**
    (a checkout with local edits, or one already newer than the release, is left alone).
    If an attempt fails, `chrysa/linkdl.py` reads *why* and makes at most three deliberate retries: a patient
    retry for flaky connections, IPv4 (or IPv6) when the error is an address-family problem, the proxy you
    entered, your browser's sign-in (read locally by yt-dlp, never copied or shown) when a login is needed,
    browser impersonation (`curl_cffi`) when a site rejects plain clients, a relaxed format, or the installed
    JavaScript runtime for YouTube. It never uses a proxy you did not give it, never repeats a
    configuration, and says plainly when a proxy, a signed-in browser, or an engine update is what is missing.
    *Download details* on a failed row shows the attempt log. Proxy (`http`, `https`, `socks4/4a/5/5h`)
    and browser choice are offered on the failed row and remembered in Chrysa's settings
    (`link.proxy`, `link.cookies_browser`); a proxy in the usual `HTTP_PROXY`/`HTTPS_PROXY` variables is
    honoured by yt-dlp itself. A playlist or channel link downloads its first video only.
  - **Understanding and ranking.** The query is matched to the title you meant and to what you are after
    (movie, episode, season, documentary; mixed results when unsure). Release names are read for resolution,
    source (WEB-DL, BluRay…), codecs, audio, HDR and release group; nothing that is not written there is
    shown. The same torrent listed by several sites appears once ("TPB · LimeTorrents"), and re-uploads of a
    release collapse into one row and become its fallbacks. Software, cracks, password/installer bait, double
    extensions, samples and implausible sizes are hidden or flagged. The order is **not** "most seeders":
    seeders only estimate availability; once Chrysa has downloaded the same torrent, release group or
    source before, the *measured* speed increasingly decides (`chrysa/ranking.py`, history in SQLite).
  - **Result rows and details.** Each row shows the title, `Movie • 1080p • WEB-DL • H.264 • AAC`, and
    size · swarm health · past speed · seeds/peers · sources. The panel on the right explains the highlighted
    result: every known fact and *why it ranks there*. Keys are unchanged: ↑/↓ move, Enter or click selects,
    **D** downloads, **C** cancels the selected download.
  - **Source health.** *Sources n/m* (beside the status line) lists each source as Healthy, Degraded, Changed,
    Offline or Disabled with its last error on hover; untick one to stop using it. A site whose page
    structure changed is reported as *changed*, an anti-bot page as *blocked*, never silently as "no
    results". Mirrors that work are remembered. Hosts, timeouts and on/off can be overridden without code in
    `~/.local/share/chrysa/sources.json`:
    `{"version": 1, "sources": {"1337x": {"hosts": ["1337x.example"], "timeout": 10, "disabled": false}}}`.
    Search, source, download and validation events are logged to `~/.local/share/chrysa/chrysa.log`
    (`CHRYSA_DEBUG=1` also prints them).
  - **Downloading.** The torrent's file list is read before anything is fetched: a torrent shipping a
    program or script (`setup.exe`, `crack.exe`, `movie.mp4.exe`, `.sh`, `.AppImage`…) is rejected, and
    only video, subtitles and artwork are fetched. The same torrent can never run twice; an equivalent
    release already downloading blocks a second one, and one already in your Library (or verified before)
    asks for a second **D**. Each download shows speed, ETA, size, peers and seeds, plus measured performance
    (average and peak). A download that genuinely stalls with no peers early on switches, at most twice, to
    an equivalent release. Unfinished downloads are saved when you quit and resume where they left off
    after *Allow Internet Access*. Downloading uses `aria2` (installed by `run.sh`) or the `libtorrent`
    Python bindings. Ctrl+D flips between Veil and Chrysa.
  - **Quarantine and validation.** Downloads land in a hidden `.chrysa-incoming` folder inside the download
    folder. When finished, the actual files are checked, not their names (`chrysa/validate.py`): unwanted
    files are removed; any file whose bytes are a program rejects the download; every video must carry a real
    container signature; `ffprobe` must find a video stream, duration and resolution; `ffmpeg` decodes the
    start and the end (truncated/corrupt files fail); ClamAV scans it if installed (otherwise the check says
    *Malware scan unavailable*, never "safe"). Only then is it moved into the download folder, and the
    Library rescans if that folder is part of it. A rejected download is deleted and never reaches the
    Library.
- **Offline thumbnails** — a `poster.jpg` / `cover.jpg` / `folder.jpg` next to a video
  is used if present; otherwise ffmpeg grabs a frame 15 % into the file (retrying
  further in if that frame is black) and caches it.

## Updating

Install Chrysa with `git clone https://github.com/AliAhmed-ui/Chrysa.git` (not the ZIP
download) and it keeps itself up to date:

```
git clone https://github.com/AliAhmed-ui/Chrysa.git
cd Chrysa && ./run.sh            # add --with-models to install Somnium's local AI without being asked
```


- **Every time Chrysa opens**, a few seconds after the window appears, it asks GitHub in the
  background whether a newer version exists. If one does, it asks **"Update and Restart"** or
  **"Later"**; nothing is installed without that answer. After updating it restarts by itself.
- **yt-dlp** (Veil's Paste Link engine) is checked at the same time and moved to its newest release
  without asking; a desktop notification says **"Veil is Updated"**.
- You never need to know which files changed. Changed Python requirements are installed with the
  update, the restart goes through `./run.sh` (which also rebuilds Somnium's engine), and the library
  database upgrades itself. Your library, watch history and settings live outside the program folder
  (see [Where things live](#where-things-live)) and are untouched by an update.
- *Settings ▸ Check for Updates Now* checks immediately; *Settings ▸ Check for Updates at Launch*
  switches both launch checks off. With it off, Chrysa never contacts GitHub by itself.
- Updates only ever fast-forward the checkout. If you edited files in the Chrysa folder or
  made local commits, Chrysa tells you instead of overwriting anything; run `git pull`
  yourself after committing or stashing.
- A copy downloaded as a ZIP has no git history, so it cannot update itself. Chrysa
  still tells you when a newer version exists; re-download it, or better, `git clone` it once
  and update from then on.

To update by hand at any time: `git pull`, then `./run.sh`.

Updates are fetched from `github.com/AliAhmed-ui/Chrysa` (`chrysa/updater.py`), which means
you run the code published there. Decline the prompt (or switch the launch check off) if you would
rather review changes before taking them. Set `CHRYSA_NO_UPDATE_CHECK=1` to disable the launch checks entirely.

## Keyboard and mouse

| Player | |
| --- | --- |
| `Space` or click | Play / pause |
| `←` / `→` | Back / forward 10 seconds |
| `↑` / `↓` or mouse wheel | Volume |
| `F` or double-click | Fullscreen |
| `N` | Next episode |
| `S` / `A` | Subtitle / audio track menu |
| `M` | Mute |
| `Home` | Start over |
| `Esc` | Leave fullscreen, then back to the library |

| Library | |
| --- | --- |
| `Ctrl+F` or `/` | Search |
| `F5` | Rescan library |
| `Esc` / `Alt+←` | Clear search / back |
| Right-click a card | Resume, start over, mark watched / unwatched, open folder |

## Requirements

**Windows 10/11 (64-bit):** double-click `run.bat` (or run `./run.sh` in Git Bash). It
installs 64-bit Python, VLC and FFmpeg with `winget` when they are missing or 32-bit,
builds `.venv` and adds a Start menu entry. At the end every OS is asked once whether to
create a desktop shortcut (`--ask-shortcut` asks again).

**Linux** with X11 or Wayland (Chrysa runs through XWayland so the video stays inside the
window). `run.sh` installs these when they are missing and asks for `sudo` only then:

| | Debian / Ubuntu | Fedora | Arch |
| --- | --- | --- | --- |
| Player | `vlc` `libvlc-dev` | `vlc` `vlc-devel` | `vlc` (`vlc-plugins-all`) |
| Thumbnails | `ffmpeg` | `ffmpeg-free` | `ffmpeg` |
| Python | `python3-venv` `python3-pip` | `python3` `python3-pip` | `python` `python-pip` |
| Qt platform plugin | `libxcb-cursor0` | `xcb-util-cursor` | `xcb-util-cursor` |

Python packages (installed into `.venv`): PyQt6, python-vlc, guessit, and `curl_cffi` (Paste Link's browser
impersonation). Paste Link also needs the yt-dlp checkout next to the Chrysa folder, which `run.sh` clones with
`git` (see Veil). SOMNIUM's engine optionally needs `cmake` and a C++23 compiler (g++ 13+ or clang 17+) to build.

`run.sh` options: `--setup-only` (prepare everything, do not start),
`--skip-system-deps` (never touch system packages), and any Chrysa option below.

## Command line

```
./run.sh --scan --list          # rescan and print what Chrysa found, no window
./run.sh --thumbnails           # pre-generate every thumbnail
./run.sh --add-folder /mnt/media
```

## Where things live

| | |
| --- | --- |
| `~/.local/share/chrysa/chrysa.db` | library, watch progress, settings (SQLite) |
| `~/.local/share/chrysa/thumbnails/` | cached frame grabs |
| `~/.local/share/chrysa/metadata/` | posters, backdrops and episode stills from *Fetch Details* |
| `~/.local/share/chrysa/somnium.db` | SOMNIUM's analysis queue and results (separate from the library database) |
| `~/.local/share/chrysa/somnium/frames/` | the frames SOMNIUM chose (*Clear Somnium Cache* deletes them) |
| `~/.local/share/chrysa/chrysa.log` | output of the last launch from the app menu |
| `~/.local/share/applications/chrysa.desktop` | launcher entry (rewritten by `run.sh`) |

Apart from the `.en.srt` files that *Fetch Subtitles* saves beside a video, Chrysa never writes into your media folders. Renaming or moving a video keeps its
watch progress (files are recognised by size and name). If a library folder is on a
drive that is not connected, its entries are kept rather than deleted.

## How files are classified

| Looks like | Becomes |
| --- | --- |
| Folder with season sub-folders | TV show; loose videos beside the seasons are *Specials* |
| Folder named `Show.S01…` or holding mostly `S01E02` files | TV show (packs of one show merge) |
| Folder named with a year or release tags, one big video | Movie (smaller videos in it are ignored) |
| Loose file with `S01E02` | Episode of the show in its name |
| Loose file with a year or release tags | Movie — unless it runs under 20 minutes |
| Any other loose file | Other video — unless it is feature length (60 min+) |
| Recordings named after a date (`Screencast From 2026-09-08…`) | Other video |

To give something its own artwork, put `poster.jpg` in a movie or show folder, or an
image with the same name as an episode next to it.

## Troubleshooting

- **Green or garbled picture** — open the `⋮` menu and switch off *Hardware Video
  Decoding* (or start with `CHRYSA_HWDEC=0 ./run.sh`).
- **Something else is off with playback** — extra libVLC options can be passed with
  `CHRYSA_VLC_ARGS`, e.g. `CHRYSA_VLC_ARGS="--verbose=2" ./run.sh`.
- **A title was parsed wrongly** — rename the folder to `Title (Year)` and rescan.
- **Start from scratch** — delete `~/.local/share/chrysa/` (library and progress) or
  `.venv/` (Python environment); `run.sh` rebuilds both.

## Development

```
.venv/bin/python -m unittest discover -s tests -t .
```

```
chrysa/
  search.py      Veil search pipeline          downloads.py   background torrent client + monitor
  bd.py          torrent sites (fetch/parse)   sources.py     source adapters, contract, health
  ranking.py     release tags, safety, scores  validate.py    file checks before the Library
  acquire.py     quarantine → Library glue     history.py     source health + download history
  linkdl.py      Paste Link: failure diagnosis, ytdlp.py  loads the local yt-dlp checkout
                 recovery planner, runner
  config.py      paths and thresholds          naming.py      guessit glue and sanity checks
  scanner.py     folder walk + classification  probe.py       ffprobe
  database.py    SQLite schema, connections    library.py     sync, queries, resume logic
  intro.py       season-level intro detection  skip_control.py  the Skip Intro pill
  thumbnails.py  ffmpeg frame grabs            subtitles.py   external subtitle discovery
  models.py      data objects, formatting      metadata.py   TVMaze/Wikipedia plots, art
  cli.py / app.py  entry points
  unblock.py     Veil's second chance: browser impersonation, cookies, proxy, Tor bridges
  doh.py         DNS-over-HTTPS for names the system resolver refuses
  bridge.py      typed local JSON contract for JARVIS (library/scene/subtitle search, playback control)
  somnium/       SOMNIUM: store.py (somnium.db), engine.py (coordinator), worker.py (protocol),
                 resources.py (when it may work), native.py (find/build the worker),
                 poster_studio.py (frame selection), poster_art.py (typography, export),
                 gpubroker.py (shared GPU lease with JARVIS and Joker)
  ui_apple/      the active GUI: theme, toggle (SOMNIUM | Veil | Chrysa), pages, player, main window,
                 somnium_page.py, somnium_service.py, somnium_settings.py, somnium_posters.py
  ui/            the original neon GUI (not used unless design.py selects it)
native/somnium-worker/  C++23 analysis worker (CMake); its unit tests: build/somnium-worker-tests
docs/          SOMNIUM_*.md: architecture, analysis, UI, performance, testing, models
tests/           unit tests for the core, plus an offscreen smoke test of the browsing UI
```

Built with [PyQt6](https://www.riverbankcomputing.com/software/pyqt/),
[libVLC](https://www.videolan.org/vlc/libvlc.html), [FFmpeg](https://ffmpeg.org/) and
[guessit](https://github.com/guessit-io/guessit).

## Chrysa Signature

The active desktop interface uses the Obsidian Signature design system. Saved appearance
choices migrate automatically on launch. See [the design system](SIGNATURE_DESIGN_SYSTEM.md)
and [visual QA](docs/signature-screenshots/README.md).

The original neon GUI remains selectable for development through `chrysa/design.py`.
