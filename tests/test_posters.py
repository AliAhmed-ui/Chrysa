"""Posters looked up when a Veil download starts and attached when it lands (chrysa.posters)."""

import os
import time
import unittest

from chrysa import metadata, posters, releases
from chrysa.models import Details
from tests.helpers import MB, LibraryCase, make_tree


class FakeWeb:
    """TVMaze and Wikipedia answers by URL; every request and image download is recorded."""

    def __init__(self):
        self.requests: list[tuple[str, dict]] = []
        self.images: list[str] = []

    def get(self, url, params):
        self.requests.append((url, params))
        if url.endswith("/search/shows"):
            return [{"show": {"id": 431, "name": "Friends", "premiered": "1994-09-22",
                              "image": {"original": "https://img/friends.jpg"}}}]
        if url == metadata.WIKIPEDIA_SEARCH:
            return {"pages": [{"key": "Heat_(1995_film)", "title": "Heat (1995 film)",
                               "description": "1995 film by Michael Mann"}]}
        if url.startswith(metadata.WIKIPEDIA_SUMMARY):
            return {"type": "standard", "extract": "A 1995 crime film.",
                    "originalimage": {"source": "https://img/heat.jpg"}}
        return None

    def download(self, url, target):
        self.images.append(url)
        with open(target, "wb") as handle:
            handle.write(b"\xff\xd8poster")
        return True


class Subject(unittest.TestCase):
    def test_movies_and_shows_need_posters_other_releases_do_not(self):
        self.assertEqual(posters.subject(releases.classify("Heat.1995.1080p.BluRay.x264")),
                         ("movie", "heat", 1995))
        self.assertEqual(posters.subject(releases.classify("Friends.S02E03.720p.WEB")), ("show", "friends", None))
        self.assertEqual(posters.subject(releases.classify("Friends.S01.Complete.1080p")), ("show", "friends", None))
        self.assertIsNone(posters.subject(None))

    def test_the_release_and_the_library_title_share_a_cache_file(self):
        self.assertEqual(posters.cache_path("/m", "movie", "heat", 1995), posters.cache_path("/m", "movie", "Heat", 1995))
        self.assertEqual(posters.cache_path("/m", "show", "Spider-Man: Noir"), "/m/poster-show-spider-man-noir.jpg")


class Attach(LibraryCase):
    def setUp(self):
        super().setUp()
        make_tree(self.media, {
            "Heat (1995)/Heat.1995.1080p.mp4": 5 * MB,
            "Tenet (2020)/Tenet.2020.1080p.mp4": 5 * MB,
            "Friends/S01/Friends.S01E01.720p.mkv": 5 * MB,
            "Friends/S01/Friends.S01E02.720p.mkv": 5 * MB,
        })
        self.scan()
        self.web = FakeWeb()
        self.lines: list[tuple[str, str]] = []
        self.folder = str(self.library.paths.metadata)
        os.makedirs(self.folder, exist_ok=True)

    def log(self, level, message):
        self.lines.append((level, message))

    def attach(self, paths):
        return posters.attach(self.library, self.library.media_under(paths), self.log, self.web.get, self.web.download)

    def test_a_poster_fetched_when_the_download_started_is_attached_without_asking_again(self):
        path = posters.prefetch(self.folder, "movie", "heat", 1995, self.log, self.web.get, self.web.download)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.web.images, ["https://img/heat.jpg"])
        self.web.requests.clear()

        self.assertEqual(self.attach([str(self.media / "Heat (1995)")]), 1)
        self.assertEqual(self.web.requests, [], "the cached poster is reused")
        heat = self.by_title("Heat")
        self.assertEqual(self.library.media_details(heat.id).image_path, path)
        self.assertEqual(posters.poster_of_movie(self.library, heat), path)

    def test_prefetching_twice_downloads_once(self):
        for _ in range(2):
            posters.prefetch(self.folder, "show", "friends", None, self.log, self.web.get, self.web.download)
        self.assertEqual(self.web.images, ["https://img/friends.jpg"])

    def test_episodes_give_their_show_a_poster_once(self):
        files = [str(self.media / "Friends/S01/Friends.S01E01.720p.mkv"), str(self.media / "Friends/S01/Friends.S01E02.720p.mkv")]
        self.assertEqual(self.attach(files), 1)
        show = self.library.shows()[0]
        self.assertTrue(posters.poster_of_show(self.library, show).endswith("poster-show-friends.jpg"))
        self.assertEqual(self.attach(files), 0, "already has one")
        self.assertEqual(len(self.web.images), 1)

    def test_an_existing_poster_is_kept(self):
        tenet = self.by_title("Tenet")
        own = os.path.join(self.folder, "mine.jpg")
        with open(own, "wb") as handle:
            handle.write(b"\xff\xd8")
        self.library.save_media_details(tenet.id, Details(plot="Time runs backwards.", image_path=own))
        self.assertEqual(self.attach([tenet.path]), 0)
        self.assertEqual(self.web.requests, [])
        self.assertEqual(self.library.media_details(tenet.id).image_path, own)

    def test_a_poster_alone_leaves_the_title_to_fetch_details(self):
        self.attach([str(self.media)])
        heat = self.by_title("Heat")
        self.assertIn(heat.id, [m.id for m in self.library.movies_missing_details()])
        self.assertIn(self.library.shows()[0].id, [s.id for s in self.library.shows_missing_details()])

    def test_fetch_details_finding_nothing_keeps_the_poster(self):
        self.attach([str(self.media / "Heat (1995)")])
        heat = self.by_title("Heat")
        poster = self.library.media_details(heat.id).image_path
        metadata.fetch_missing_details(self.library, self.log, get=lambda url, params: None,
                                       download=self.web.download, online=lambda: True, pause=0)
        details = self.library.media_details(heat.id)
        self.assertEqual(details.image_path, poster)
        self.assertGreater(details.fetched_at, time.time() - 60)

    def test_offline_is_logged_not_raised(self):
        def offline(url, params):
            raise metadata.NetworkError("no route")
        count = posters.attach(self.library, self.library.media_under([str(self.media)]), self.log, offline,
                               self.web.download)
        self.assertEqual(count, 0)
        self.assertTrue(any(level == "WARN" for level, _ in self.lines))

    def test_media_under_matches_files_and_folders_only(self):
        self.assertEqual({m.title for m in self.library.media_under([str(self.media / "Heat (1995)")])}, {"Heat"})
        self.assertEqual(self.library.media_under([str(self.media / "Heat")]), [], "a prefix is not a folder")
        tenet = self.by_title("Tenet")
        self.assertEqual([m.id for m in self.library.media_under([tenet.path])], [tenet.id])


if __name__ == "__main__":
    unittest.main()
