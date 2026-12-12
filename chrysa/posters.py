"""Posters for what Veil downloads.

When a download starts (or resumes), the poster of its show or movie is looked up by the
release's title and kept in the metadata folder; when the download lands in the Library, that
poster is attached to the new item. A title that already has a poster (a cover image beside the
files, or one saved by *Fetch Details*) is left alone. Shows come from TVMaze and movies from
Wikipedia, like *Fetch Details*; only titles are sent.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable

from . import releases
from .library import Library
from .metadata import Download, JsonGet, download_image, find_poster, get_json
from .models import Media, Show
from .subtitles import LogFn

SHOW, MOVIE = "show", "movie"


def subject(release: releases.Release | None) -> tuple[str, str, int | None] | None:
    """``(kind, title, year)`` a release needs a poster for, or None (not a movie or show)."""
    if release is None or not release.title:
        return None
    if release.kind == releases.MOVIE:
        return MOVIE, release.title, release.year
    if release.kind in (releases.SEASON, releases.EPISODE):
        return SHOW, release.title, release.year
    return None


def cache_path(folder: str, kind: str, title: str, year: int | None = None) -> str:
    """Where the poster of *title* is kept, named so the release and the Library item find the same file."""
    slug = releases.normalise(title).replace(" ", "-") or "untitled"
    suffix = f"-{year}" if year and kind == MOVIE else ""  # shows: release years are rare and unreliable
    return os.path.join(folder, f"poster-{kind}-{slug}{suffix}.jpg")


def _existing(path: str | None) -> str | None:
    return path if path and os.path.isfile(path) and os.path.getsize(path) > 0 else None


def prefetch(
    folder: str, kind: str, title: str, year: int | None, log: LogFn,
    get: JsonGet = get_json, download: Download = download_image,
) -> str | None:
    """The local poster of *title*, downloaded unless it is already there. None if none was found."""
    target = cache_path(folder, kind, title, year)
    if _existing(target):
        return target
    if kind == MOVIE and year and _existing(cache_path(folder, kind, title)):
        return cache_path(folder, kind, title)
    url = find_poster(kind, title, year, get)
    if url and download(url, target):
        log("OK", f"Poster saved for {title}.")
        return target
    log("INFO", f"No poster found online for {title}.")
    return None


def poster_of_show(library: Library, show: Show) -> str | None:
    details = library.show_details(show.id)
    return _existing(show.cover_path) or _existing(details.image_path if details else None)


def poster_of_movie(library: Library, media: Media) -> str | None:
    details = library.media_details(media.id)
    return _existing(media.cover_path) or _existing(details.image_path if details else None)


def attach(
    library: Library, items: Iterable[Media], log: LogFn,
    get: JsonGet = get_json, download: Download = download_image,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Give each movie, and the show of each episode, in *items* a poster if it has none. Returns how many got one.

    Never raises: a title the web does not know, or a lost connection, is logged and skipped.
    """
    folder = str(library.paths.metadata)
    shows: dict[int, Show] = {}
    movies: list[Media] = []
    for media in items:
        if media.show_id is not None:
            if media.show_id not in shows and (show := library.show(media.show_id)) is not None:
                shows[media.show_id] = show
        elif media.kind == "movie":
            movies.append(media)
    attached = 0
    jobs: list[tuple[str, Callable[[], str | None], Callable[[str], None]]] = []
    for show in shows.values():
        if not poster_of_show(library, show):
            jobs.append((show.title, lambda s=show: prefetch(folder, SHOW, s.title, s.year, log, get, download),
                         lambda path, s=show: library.set_show_poster(s.id, path)))
    for movie in movies:
        if not poster_of_movie(library, movie):
            jobs.append((movie.title, lambda m=movie: prefetch(folder, MOVIE, m.title, m.year, log, get, download),
                         lambda path, m=movie: library.set_media_poster(m.id, path)))
    for title, find, store in jobs:
        if should_stop():
            break
        try:
            path = find()
        except Exception as error:  # offline, an odd answer: the next download tries again
            log("WARN", f"Poster for {title}: {type(error).__name__}: {error}")
            continue
        if path:
            store(path)
            attached += 1
    return attached
