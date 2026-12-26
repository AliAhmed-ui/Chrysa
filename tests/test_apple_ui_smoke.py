"""The browsing UI, built without a display (Qt's offscreen platform).

This does not exercise the video player (that needs a real X server and libVLC);
it checks that the window builds, fills its pages from a library and navigates.
"""

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.helpers import MB, LibraryCase, make_tree  # noqa: E402

try:
    from PyQt6.QtCore import QEventLoop, QTimer, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QLabel, QMenu, QPushButton

    from chrysa.ui_apple import theme
    from chrysa.ui_apple.main_window import MainWindow
    from chrysa.ui_apple.pages import season_name
    from chrysa.ui_apple.services import IntroService

    HAVE_QT = True
except ImportError:  # pragma: no cover - PyQt6 is a hard requirement of the app itself
    HAVE_QT = False

GB = 1024 * MB


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class BrowsingWindow(LibraryCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["chrysa-tests"])
        theme.apply(cls.app)

    def setUp(self):
        super().setUp()
        make_tree(self.media, {
            "Heat (1995) [1080p]/Heat.1995.1080p.mp4": 2 * GB,
            "Tenet (2020) [1080p]/Tenet.2020.1080p.mp4": 2 * GB,
            "ES_Project_Demo.mp4": 5 * MB,
            **{f"Friends/S01/Friends.S01E{n:02d}.The.One.Numbered.{n}.720p.mkv": 200 * MB for n in range(1, 5)},
            **{f"Friends/S02/Friends.S02E{n:02d}.720p.mkv": 200 * MB for n in range(1, 3)},
        })
        self.default_duration = 1300.0
        self.durations.update({"Heat.1995.1080p.mp4": 10227.0, "Tenet.2020.1080p.mp4": 9009.0, "ES_Project_Demo.mp4": 14.0})
        self.scan()
        self.window = MainWindow(self.library)
        self.window.resize(1280, 760)
        self.window.show()
        self.addCleanup(self._close)
        # No rescan runs at start-up; make sure nothing is in flight before poking at the window.
        self.wait_for(lambda: not self.window.is_scanning)

    def _close(self):
        self.window.close()
        self.spin(50)

    def test_analytics_dashboard_is_available_from_settings(self):
        from chrysa.ui_apple.analytics import AnalyticsDashboardWidget

        movie = self.library.movies()[0]
        self.library.save_progress(movie.id, 600, movie.duration)
        dialog = AnalyticsDashboardWidget(self.library, self.window)
        dialog.show()
        settings = self.window._settings_menu()
        analytics = next(action.menu() for action in settings.actions() if action.text() == "Watch Analytics")
        self.assertEqual([action.text() for action in analytics.actions()],
                         ["View Watch Analytics…", "Enable Watch Analytics"])
        self.assertEqual(dialog._total.text(), "0.17 h")
        self.assertEqual(dialog._rate.text(), "0%")
        dialog.grab()  # paints the charts
        dialog.close()

    def test_skip_intro_button_follows_the_intro_window(self):
        player = self.window.player
        player._intro = (20.0, 65.0)
        player._position_valid = True
        player._update_skip_intro(5.0)
        self.assertFalse(player._skip_intro.isVisibleTo(player))
        player._update_skip_intro(30.0)
        self.assertTrue(player._skip_intro.isVisibleTo(player))
        player._update_skip_intro(64.5)  # the last second is not worth a button
        self.spin(300)  # it eases out
        self.assertFalse(player._skip_intro.isVisibleTo(player))
        player._intro = None
        player._update_skip_intro(30.0)
        self.assertFalse(player._skip_intro.isVisibleTo(player))

    def spin(self, ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def wait_for(self, condition, timeout_ms=8000):
        waited = 0
        while not condition() and waited < timeout_ms:
            self.spin(50)
            waited += 50
        self.assertTrue(condition(), "timed out waiting for the UI")

    def titles(self, row):
        return [card.model.title for card in row.cards()]

    def test_home_collection_groups_shows_movies_and_others_in_order(self):
        home = self.window.home
        headings = [label for label in home.collection.findChildren(QLabel) if label.isVisible()]
        self.assertEqual([label.text() for label in headings], ["The Collection", "Shows", "Movies", "Others"])
        positions = [label.mapTo(home.collection, label.rect().topLeft()).y() for label in headings]
        self.assertEqual(positions, sorted(set(positions)))
        self.assertFalse(home.collection.findChildren(QPushButton, "collectionFilter"))
        self.assertEqual(self.titles(home.collection_grids["shows"]), ["Friends"])
        self.assertEqual(self.titles(home.collection_grids["movies"]), ["Heat", "Tenet"])
        self.assertEqual(self.titles(home.collection_grids["others"]), ["ES Project Demo"])
        self.assertEqual(home.collection_grids["movies"].cards()[0].model.subtitle, "1995")
        self.assertTrue(home.continue_row.isHidden(), "nothing has been watched yet")
        self.assertFalse(self.window.grab().isNull())

    def test_continue_watching_row_follows_progress(self):
        heat = self.by_title("Heat")
        episode = self.library.episodes(self.library.shows()[0].id)[1]
        self.library.save_progress(heat.id, 4000, 10227)
        self.library.save_progress(episode.id, 600, 1300)
        self.window.reload()
        cards = self.window.home.continue_row.cards()
        self.assertEqual([(c.model.title, c.model.subtitle) for c in cards],
                         [("Friends", "S1:E2 · 12m left"), ("Heat", "1h 44m left")])
        self.assertAlmostEqual(cards[1].model.progress, 4000 / 10227, places=3)
        self.assertFalse(self.window.home.continue_row.isHidden())

    def test_continue_watching_shows_posters_not_frames(self):
        heat = self.by_title("Heat")
        show = self.library.shows()[0]
        episode = self.library.episodes(show.id)[0]
        art = {}
        for name in ("heat", "friends"):
            art[name] = str(self.tmp / f"{name}.jpg")
            with open(art[name], "wb") as handle:
                handle.write(b"\xff\xd8")
        self.library.set_media_poster(heat.id, art["heat"])
        self.library.set_show_poster(show.id, art["friends"])
        self.library.save_progress(heat.id, 4000, 10227)
        self.library.save_progress(episode.id, 600, 1300)
        tenet = self.by_title("Tenet")
        self.library.save_progress(tenet.id, 100, 9009)
        self.window.reload()
        cards = {c.model.title: c.model for c in self.window.home.continue_row.cards()}
        self.assertEqual((cards["Heat"].image, cards["Heat"].poster, cards["Heat"].poster_art), (art["heat"], True, True))
        self.assertEqual(cards["Friends"].image, art["friends"], "an episode shows its series' poster")
        self.assertFalse(cards["Tenet"].poster_art, "no poster yet: a typographic cover, not a random frame")

    def test_downloads_look_up_posters_when_they_start_and_when_they_land(self):
        from unittest import mock

        from chrysa import releases

        window = self.window
        with mock.patch.object(window.posters, "prefetch") as prefetch, \
             mock.patch.object(window.posters, "attach") as attach:
            window.download_page.releaseStarted.emit(releases.classify("Arrival.2016.1080p.BluRay.x264"))
            window.download_page.releaseStarted.emit(releases.classify("Friends.S03E01.720p.WEB"))
            window.download_page.releaseStarted.emit(None)  # a pasted link
            self.assertEqual(prefetch.call_args_list, [mock.call("movie", "arrival", 2016),
                                                       mock.call("show", "friends", None)])
            make_tree(self.media, {"Arrival (2016)/Arrival.2016.1080p.mp4": 5 * MB})
            landed = str(self.media / "Arrival (2016)")
            window._media_admitted([landed])
            self.wait_for(lambda: attach.called)
            self.assertEqual(attach.call_args.args[0], [landed])

    def test_expandable_search_returns_to_the_grouped_collection(self):
        window = self.window
        home = window.home

        self.assertFalse(window.top_bar.search_tray.isVisible())
        window.top_bar.search_button.click()
        self.assertTrue(window.top_bar.search_tray.isVisible())
        window.top_bar.search.setText("tenet")
        self.wait_for(lambda: window.pages.currentWidget() is window.search_page)
        movies = window.search_page._sections["movies"][1].cards()
        self.assertEqual([c.model.title for c in movies], ["Tenet"])
        QTest.keyClick(window.top_bar.search, Qt.Key.Key_Escape)
        self.wait_for(lambda: window.pages.currentWidget() is home)
        self.assertFalse(window.top_bar.search_tray.isVisible())
        self.assertEqual(self.titles(home.collection_grids["shows"]), ["Friends"])
        self.assertEqual(self.titles(home.collection_grids["movies"]), ["Heat", "Tenet"])

    def test_library_shortcuts_remain_active_from_header_focus(self):
        from unittest import mock

        window = self.window
        button = window.top_bar.search_button
        button.setFocus()
        self.spin(30)
        with mock.patch.object(window, "rescan") as rescan:
            QTest.keyClick(button, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
            rescan.assert_called_once_with(manual=True)
        button.click()
        window.top_bar.close_search_button.setFocus()
        QTest.keyClick(window.top_bar.close_search_button, Qt.Key.Key_Escape)
        self.assertFalse(window.top_bar.search_tray.isVisible())

    def test_show_page_lists_seasons_and_episodes(self):
        window = self.window
        show = self.library.shows()[0]
        episodes = self.library.episodes(show.id)
        self.library.save_progress(episodes[0].id, 1290, 1300)  # finished
        self.library.save_progress(episodes[1].id, 400, 1300)   # in progress, watched last
        window.open_show(show)
        page = window.show_page
        self.assertIs(window.pages.currentWidget(), page)
        self.assertEqual([page._seasons.itemText(i) for i in range(page._seasons.count())], ["Season 1", "Season 2"])
        self.assertEqual(page.banner._play.text(), "Resume S1:E2")
        self.assertEqual([row._button.text() for row in page._rows], ["Play Again", "Resume", "Play", "Play"])
        self.assertEqual([row.media.title for row in page._rows][:2], ["The One Numbered 1", "The One Numbered 2"])

        page._seasons.setCurrentIndex(1)
        self.assertEqual([row.media.episode_code for row in page._rows], ["S2:E1", "S2:E2"])
        self.assertEqual([row.media.title for row in page._rows], ["Episode 1", "Episode 2"])
        window.go_back()
        self.assertIs(window.pages.currentWidget(), window.home)

    def test_removed_show_closes_its_page(self):
        import shutil

        window = self.window
        window.open_show(self.library.shows()[0])
        shutil.rmtree(self.media / "Friends")
        window.rescan(manual=True)
        self.wait_for(lambda: not window.is_scanning and window.pages.currentWidget() is window.home)
        self.assertEqual(self.titles(window.home.collection_grids["shows"]), [])
        self.assertTrue(window.home.collection_grids["shows"].parentWidget().isHidden())

    def test_intros_are_looked_for_at_launch_without_a_scan(self):
        with mock.patch.object(IntroService, "queue_missing") as queue:
            window = MainWindow(self.library)
            self.addCleanup(window.close)
            self.wait_for(lambda: queue.called)
            self.assertFalse(window.is_scanning)

    def test_a_download_finishing_during_a_scan_is_scanned_afterwards(self):
        window = self.window
        window.rescan(manual=True)
        self.assertTrue(window.is_scanning)
        make_tree(self.media, {"Dune (2021) [1080p]/Dune.2021.1080p.mp4": 2 * GB})
        window._media_admitted([self.media / "Dune (2021) [1080p]" / "Dune.2021.1080p.mp4"])
        self.assertTrue(window._rescan_queued)
        self.wait_for(lambda: not window.is_scanning and "Dune" in {m.title for m in self.library.movies()})

    def test_signature_renders_home_and_collection_without_theme_switch(self):
        window = self.window
        self.assertFalse(hasattr(window.top_bar, "theme_button"))
        self.assertIn(theme.BG, self.app.styleSheet())
        for tab in ("movies", "home"):
            window.show_tab(tab)
            self.assertFalse(window.grab().isNull())

    def test_management_actions_and_activity_are_contextual(self):
        window = self.window
        self.assertIsNone(window.findChild(type(window.top_bar), "sidebar"))
        from unittest import mock

        button = window.top_bar.library_tools_button
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), "Library tools")
        with mock.patch.object(window, "_display_header_menu") as display, \
             mock.patch.object(window, "fetch_details") as fetch_details, \
             mock.patch.object(window, "fetch_subtitles") as fetch_subtitles:
            button.click()
            menu, _position = display.call_args.args
            actions = {action.text(): action for action in menu.actions() if not action.isSeparator()}
            self.assertEqual(set(actions), {
                "Add Folders…", "Manage Folders…", "Rescan Library",
                "Fetch Subtitles", "Fetch Details", "Watch Analytics",
            })
            self.assertEqual(actions["Fetch Subtitles"].toolTip(), "Uses internet access")
            self.assertEqual(actions["Fetch Details"].toolTip(), "Uses internet access")
            actions["Fetch Details"].trigger()
            actions["Fetch Subtitles"].trigger()
            fetch_details.assert_called_once()
            fetch_subtitles.assert_called_once()
        self.assertFalse(window.top_bar.activity_drawer.isVisible())
        window.top_bar.activity.log("INFO", "Testing activity")
        window.top_bar.activity_button.click()
        self.assertTrue(window.top_bar.activity_drawer.isVisible())
        self.assertIn("Testing activity", window.top_bar.activity.toPlainText())
        window.top_bar.activity_drawer.close()

    def test_card_details_are_contextual(self):
        heat = self.by_title("Heat")
        self.library.save_progress(heat.id, 4000, 10227)
        self.window.reload()
        home = self.window.home
        collection_cards = [card for grid in home.collection_grids.values() for card in grid.cards()]
        for card in [*home.continue_row.cards(), *collection_cards]:
            self.assertIsNotNone(card._details)
            self.assertTrue(card._details.isHidden())
        card = home.continue_row.cards()[0]
        card.setFocus()
        self.spin(20)
        self.assertTrue(card._details.isVisible())

    def test_contextual_details_disappear_when_focus_leaves_the_action(self):
        window = self.window
        first, second = window.home.collection_grids["movies"].cards()
        first.setFocus()
        self.spin(15)
        first._details.setFocus()
        self.assertTrue(first._details.isVisible())
        second.setFocus()
        self.spin(15)
        self.assertTrue(first._details.isHidden())

    def test_details_button_opens_the_movie_and_show_pages(self):
        window = self.window
        heat = window.home.collection_grids["movies"].cards()[0]
        heat._details.click()
        self.assertIs(window.pages.currentWidget(), window.movie_page)
        self.assertEqual(window.movie_page.banner._title, "Heat")
        self.assertEqual(window.movie_page.banner._play.text(), "Play")
        window.go_back()
        self.assertIs(window.pages.currentWidget(), window.home)

        show = window.home.collection_grids["shows"].cards()[0]
        show._details.click()
        self.assertIs(window.pages.currentWidget(), window.show_page)
        window.go_back()

        episode = self.library.episodes(self.library.shows()[0].id)[1]
        self.library.save_progress(episode.id, 600, 1300)
        window.reload()
        window.home.continue_row.cards()[0]._details.click()  # an episode opens its show
        self.assertIs(window.pages.currentWidget(), window.show_page)
        self.assertEqual(window.show_page.banner._play.text(), "Resume S1:E2")

    def test_fetched_details_fill_the_detail_pages(self):
        from chrysa.models import Details

        window, library = self.window, self.library
        heat, show = self.by_title("Heat"), library.shows()[0]
        episode = library.episodes(show.id)[0]
        library.save_media_details(heat.id, Details(plot="A heist crew.", rating=7.9, air_date="1995-12-15"))
        library.save_show_details(show.id, Details(plot="Six friends.", rating=8.5))
        library.save_media_details(episode.id, Details(plot="The one where it starts."))

        window.open_details(heat)
        page = window.movie_page
        self.assertEqual(page._plot.text(), "A heist crew.")
        self.assertFalse(page._plot.isHidden())
        self.assertIn("★ 7.9", page.banner._meta)
        self.assertEqual(page._facts.text(), "Released 1995-12-15")
        page.grab()

        window.open_show(show)
        page = window.show_page
        self.assertEqual(page._plot.text(), "Six friends.")
        self.assertIn("★ 8.5", page.banner._meta)
        self.assertEqual(page._rows[0]._plot, "The one where it starts.")
        self.assertEqual(page._rows[1]._plot, "")
        page.grab()

    def test_fetch_details_runs_in_the_background_and_refreshes_the_page(self):
        from unittest import mock

        from chrysa import metadata
        from chrysa.models import Details

        window, library = self.window, self.library
        heat = self.by_title("Heat")

        def fake_fetch(lib, log, should_stop, **_):
            lib.save_media_details(heat.id, Details(plot="A heist crew.", fetched_at=1.0))
            log("OK", "Heat: plot and artwork saved.")
            return metadata.DetailsSummary(movies=1)

        window.open_details(heat)
        with mock.patch("chrysa.ui_apple.services.fetch_missing_details", fake_fetch):
            window.fetch_details()
            busy_menu = window._library_menu(QMenu(window))
            self.assertFalse(next(action for action in busy_menu.actions() if action.text().startswith("Fetch Details")).isEnabled())
            self.wait_for(lambda: window._details_fetch is None)
        menu = window._library_menu(QMenu(window))
        self.assertTrue(next(action for action in menu.actions() if action.text() == "Fetch Details").isEnabled())
        self.assertEqual(window.movie_page._plot.text(), "A heist crew.")

    def test_a_found_update_is_offered_then_installed_and_restarted(self):
        from unittest import mock

        from chrysa import updater

        window, library = self.window, self.library
        self.assertFalse(window._update_timer.isActive(), "the tests disable the launch check")
        asked = []

        def fake(apply=True, **_):
            asked.append(apply)
            if apply:
                return updater.UpdateResult(updater.UPDATED, "Chrysa 1.1.0 was installed.", "1.0.0", "1.1.0")
            return updater.UpdateResult(updater.AVAILABLE, "Chrysa 1.1.0 is available.", "1.0.0", "1.1.0")

        with mock.patch("chrysa.ui_apple.services.check_for_update", fake), \
             mock.patch.object(window, "_offer_update", side_effect=lambda result: window._install_update()) as offer, \
             mock.patch.object(window, "restart") as restart:
            window.check_for_updates()
            self.wait_for(lambda: restart.called)
        self.assertEqual(asked, [False, True], "it asks first; it installs only after the answer")
        self.assertEqual(offer.call_args.args[0].new_version, "1.1.0")
        self.assertIsNotNone(library.setting(updater.LAST_CHECK_SETTING))

    def test_declining_the_update_installs_nothing(self):
        from unittest import mock

        from chrysa import updater

        window = self.window
        available = updater.UpdateResult(updater.AVAILABLE, "Chrysa 1.1.0 is available.", "1.0.0", "1.1.0")
        with mock.patch("chrysa.ui_apple.main_window.QMessageBox.exec"), \
             mock.patch.object(window, "_install_update") as install:
            window._offer_update(available)  # exec() returns without a click: "Later"
        install.assert_not_called()

    def test_a_new_ytdlp_is_announced_as_veil_updated(self):
        from unittest import mock

        from chrysa import updater

        window = self.window
        updated = updater.UpdateResult(updater.UPDATED, "yt-dlp was updated from 2026.10.26 to 2026.12.06.",
                                       "2026.10.26", "2026.12.06")
        with mock.patch("chrysa.ui_apple.services.update_ytdlp", lambda *a, **k: updated), \
             mock.patch("chrysa.ui_apple.notify.desktop") as desktop:
            window.update_veil()
            self.wait_for(lambda: window._ytdlp_update is None)
        desktop.assert_called_once()
        self.assertEqual(desktop.call_args.args[0], "Veil is Updated")
        self.assertIn("2026.12.06", window.top_bar.activity.toPlainText())

        current = updater.UpdateResult(updater.CURRENT, "yt-dlp 2026.12.06 is current.", "2026.12.06")
        with mock.patch("chrysa.ui_apple.services.update_ytdlp", lambda *a, **k: current), \
             mock.patch("chrysa.ui_apple.notify.desktop") as desktop:
            window.update_veil()
            self.wait_for(lambda: window._ytdlp_update is None)
        desktop.assert_not_called()

    def test_restart_starts_a_waiting_copy_and_quits(self):
        from unittest import mock

        from chrysa import updater

        window = self.window
        seen = {}

        def start(program, arguments, workdir):
            seen["env"] = os.environ.get(updater.RESTARTED_ENV)
            seen["command"] = [program, *arguments]
            return True, 1234

        with mock.patch("chrysa.ui_apple.main_window.QProcess.startDetached", side_effect=start), \
             mock.patch("chrysa.ui_apple.main_window.QApplication.quit") as quit_app, \
             mock.patch.object(window, "close") as close:
            window.restart()
        self.assertEqual(seen["env"], "1")
        self.assertIn("chrysa", " ".join(seen["command"]).lower())
        self.assertIsNone(os.environ.get(updater.RESTARTED_ENV))
        close.assert_called_once()
        quit_app.assert_called_once()

    def test_offline_update_check_is_silent_and_tried_again_next_launch(self):
        from unittest import mock

        from chrysa import updater

        window, library = self.window, self.library
        offline = updater.UpdateResult(updater.OFFLINE, "Could not reach GitHub to check for updates.")
        with mock.patch("chrysa.ui_apple.services.check_for_update", lambda *a, **k: offline):
            window.check_for_updates()
            self.wait_for(lambda: window._update_check is None)
        self.assertEqual(window.top_bar.status.text(), "")
        self.assertIsNone(library.setting(updater.LAST_CHECK_SETTING), "an unanswered check must not use up the day")

    def test_season_names(self):
        self.assertEqual([season_name(n) for n in (1, 12, 0, -1)], ["Season 1", "Season 12", "Specials", "Other Episodes"])


if __name__ == "__main__":
    unittest.main()
