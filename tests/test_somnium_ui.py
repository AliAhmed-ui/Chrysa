"""SOMNIUM | Veil | Chrysa: the destination control, navigation and state preservation, and the SOMNIUM
destination in each of its states. Built offscreen; the player and the analysis worker are stood in for."""

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.helpers import MB, LibraryCase, make_tree  # noqa: E402

try:
    from PyQt6.QtCore import QEvent, QEventLoop, QPoint, Qt, QTimer
    from PyQt6.QtGui import QColor, QFontMetrics, QImage, QKeyEvent, QShortcut
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication

    from chrysa.somnium import ENABLED_SETTING, MODE_SETTING, SPOILER_SETTING
    from chrysa.somnium import store as st
    from chrysa.ui_apple import theme
    from chrysa.ui_apple.main_window import MainWindow
    from chrysa.ui_apple.somnium_settings import SomniumSettingsDialog
    from chrysa.ui_apple.toggle import DestinationControl, ModeSwitch

    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

GB = 1024 * MB
WORKER = "chrysa.somnium.native.worker_path"


class QtCase(LibraryCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["chrysa-tests"])
        theme.apply(cls.app)

    def spin(self, ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def wait_for(self, condition, timeout_ms=5000):
        waited = 0
        while not condition() and waited < timeout_ms:
            self.spin(20)
            waited += 20
        self.assertTrue(condition())

    def make_window(self):
        picked = str(self.tmp / "downloads")
        patcher = mock.patch("chrysa.ui_apple.main_window.QFileDialog.getExistingDirectory", return_value=picked)
        patcher.start()
        self.addCleanup(patcher.stop)
        window = MainWindow(self.library)
        window.resize(1280, 760)
        window.show()
        self.addCleanup(self._close, window)
        return window

    def _close(self, window):
        window.close()
        self.spin(30)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class Control(QtCase):
    def test_three_destinations_in_order_with_exact_names(self):
        switch = ModeSwitch()
        self.assertEqual([switch.toggle.label(i) for i in range(3)], ["SOMNIUM", "Veil", "Chrysa"])
        self.assertEqual(switch.keys(), ["somnium", "veil", "chrysa"])
        self.assertEqual(switch.destination(), "chrysa")  # the Library stays where Chrysa opens

    def test_segments_are_equal_and_labels_fit(self):
        control = DestinationControl(["SOMNIUM", "Veil", "Chrysa"])
        control.resize(control.sizeHint())
        widths = {round(control._cell(i).width(), 3) for i in range(3)}
        self.assertEqual(len(widths), 1)
        for i in range(3):
            label = control.label(i)
            advance = QFontMetrics(control._font(label)).horizontalAdvance(label)
            self.assertLessEqual(advance + 24, control._cell(i).width(), label)  # at least 12 px either side
        self.assertLessEqual(control.sizeHint().height(), 40)
        self.assertLess(control.sizeHint().width(), 420)  # restrained, not a banner

    def test_keyboard_and_signals(self):
        control = DestinationControl(["SOMNIUM", "Veil", "Chrysa"])
        seen = []
        control.currentChanged.connect(seen.append)
        for key in (Qt.Key.Key_Right, Qt.Key.Key_Right, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_Left):
            control.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(seen, [1, 2, 0, 2, 1])  # Right at the end does nothing
        control.set_index(0, emit=False)
        self.assertEqual(seen[-1], 1)
        self.assertEqual(control.index(), 0)

    def test_the_thumb_glides_and_can_be_turned_around(self):
        theme.set_reduced_motion(False)
        self.addCleanup(theme.set_reduced_motion, None)
        control = DestinationControl(["SOMNIUM", "Veil", "Chrysa"])
        control.show()
        control.set_index(2, animate=False)
        control.set_index(0)
        self.spin(60)
        middle = control.position
        self.assertTrue(0.0 < middle < 2.0)  # moving, not jumping
        control.set_index(2)  # interrupted: turns around from where it is
        self.assertAlmostEqual(control._animation.startValue(), middle, delta=0.3)
        self.wait_for(lambda: abs(control.position - 2.0) < 1e-6, 1000)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class Navigation(QtCase):
    def setUp(self):
        super().setUp()
        make_tree(self.media, {
            "Heat (1995) [1080p]/Heat.1995.1080p.mp4": 2 * GB,
            "Tenet (2020) [1080p]/Tenet.2020.1080p.mp4": 2 * GB,
            **{f"Friends/S01/Friends.S01E{n:02d}.720p.mkv": 200 * MB for n in range(1, 4)},
        })
        self.durations.update({"Heat.1995.1080p.mp4": 10227.0, "Tenet.2020.1080p.mp4": 9009.0})
        self.default_duration = 1300.0
        self.scan()
        self.window = self.make_window()

    def test_starts_in_chrysa_and_maps_the_old_modes(self):
        window = self.window
        self.assertIs(window.root.currentWidget(), window.browser)
        self.assertEqual(window.destination(), "chrysa")
        window.set_library_mode(False)
        self.assertIs(window.root.currentWidget(), window.download_page)
        self.assertEqual(window.mode_switch.destination(), "veil")
        window.set_library_mode(True)
        self.assertEqual(window.destination(), "chrysa")

    def test_clicking_each_segment(self):
        window, control = self.window, self.window.mode_switch.toggle
        destinations = (window.somnium_page, window.download_page, window.browser)
        for index, page in enumerate(destinations):
            QTest.mousePress(control, Qt.MouseButton.LeftButton, pos=control._cell(index).center().toPoint())
            QTest.mouseRelease(control, Qt.MouseButton.LeftButton, pos=control._cell(index).center().toPoint())
            self.assertIs(window.root.currentWidget(), page)
            self.assertTrue(page.isVisible())

    def test_shortcuts_for_each_destination(self):
        keys = {s.key().toString() for s in self.window.findChildren(QShortcut)}
        self.assertTrue({"Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+D"} <= keys)

    def test_each_destination_keeps_its_state(self):
        window = self.window
        window.top_bar.search.setText("heat")
        self.wait_for(lambda: window.pages.currentWidget() is window.search_page)
        scroll = window.search_page.verticalScrollBar()
        window.show_destination("veil")
        window.download_page.search_box.setText("dune 2021")
        window.show_destination("somnium")
        window.show_destination("chrysa")
        self.assertIs(window.pages.currentWidget(), window.search_page)
        self.assertEqual(window.top_bar.search.text(), "heat")
        self.assertEqual(scroll.value(), window.search_page.verticalScrollBar().value())
        window.show_destination("veil")
        self.assertEqual(window.download_page.search_box.text(), "dune 2021")
        window.show_destination("chrysa")
        window.open_details(self.by_title("Heat"))
        window.show_destination("somnium")
        window.show_destination("chrysa")
        self.assertIs(window.pages.currentWidget(), window.movie_page)  # the open detail page is still open

    def test_switching_never_touches_downloads_or_analysis(self):
        window = self.window
        engine = mock.MagicMock()
        engine.status.return_value = window.somnium.status()
        window.somnium.engine = engine
        with mock.patch.object(window.download_page, "shutdown") as shutdown:
            for key in ("somnium", "veil", "chrysa", "veil", "somnium", "chrysa") * 3:
                window.show_destination(key)
            shutdown.assert_not_called()
        called = {c[0] for c in engine.method_calls} - {"status"}
        self.assertFalse(called & {"stop", "set_enabled", "set_mode", "clear_cache", "reanalyse"}, called)
        window.somnium.engine = None

    def test_rapid_switching_settles_cleanly(self):
        theme.set_reduced_motion(False)
        self.addCleanup(theme.set_reduced_motion, None)
        window = self.window
        for key in ("somnium", "veil", "chrysa", "somnium", "veil") * 4:
            window.show_destination(key)
        self.assertIs(window.root.currentWidget(), window.download_page)
        self.assertEqual(window.mode_switch.destination(), "veil")
        self.wait_for(lambda: not window._crossfade.isVisible(), 1500)  # one fade, then gone

    def test_play_from_a_moment_returns_to_somnium(self):
        window = self.window
        heat = self.by_title("Heat")
        window.show_destination("somnium")
        with mock.patch.object(window.player, "play", return_value=True) as play, \
                mock.patch.object(window.somnium, "set_playing") as playing:
            window.play_at(heat.id, 4242.5)
            self.assertIs(window.root.currentWidget(), window.player)
            self.assertEqual(play.call_args.args[2], 4242.5)
            self.assertFalse(window.top_bar.isVisible())
            playing.assert_called_with(True)
            window._player_closed()
            playing.assert_called_with(False)
        self.assertIs(window.root.currentWidget(), window.somnium_page)
        self.assertEqual(window.mode_switch.destination(), "somnium")

    def test_open_in_chrysa_shows_the_existing_details(self):
        window = self.window
        window.show_destination("somnium")
        window.open_in_chrysa(self.by_title("Heat").id)
        self.assertEqual(window.destination(), "chrysa")
        self.assertIs(window.pages.currentWidget(), window.movie_page)
        window.open_in_chrysa(_episode(self).id)  # an episode opens its show's page
        self.assertIs(window.pages.currentWidget(), window.show_page)


def _episode(case):
    con = case.library.db.connection()
    row = con.execute("SELECT id FROM media WHERE kind = 'episode' LIMIT 1").fetchone()
    return case.library.media(row["id"])


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class Destination(QtCase):
    """The SOMNIUM destination's states, with frames written straight into its store."""

    def setUp(self):
        super().setUp()
        make_tree(self.media, {
            "Heat (1995) [1080p]/Heat.1995.1080p.mp4": 2 * GB,
            "Tenet (2020) [1080p]/Tenet.2020.1080p.mp4": 2 * GB,
        })
        self.durations.update({"Heat.1995.1080p.mp4": 10000.0, "Tenet.2020.1080p.mp4": 9000.0})
        self.scan()

    def study(self, window, title, times):
        """What a finished analysis leaves behind: an asset, real JPEG frames, a completed item."""
        service = window.somnium
        media = self.by_title(title)
        service.store.sync(service._refs(first=True))
        asset = service.store.record_probe(media.id, {"fingerprint": f"s1-{media.id:032d}", "size": 1, "duration": media.duration}, 1)
        directory = service.store.asset_dir(f"s1-{media.id:032d}")
        directory.mkdir(parents=True, exist_ok=True)
        frames = []
        for n, t in enumerate(times):
            image = QImage(320, 136, QImage.Format.Format_RGB32)
            image.fill(QColor.fromHsv((n * 40) % 360, 160, 180))
            path = directory / f"f{int(t * 1000):09d}.jpg"
            image.save(str(path), "JPG")
            frames.append({"time": t, "path": str(path), "width": 320, "height": 136, "luma": 0.4, "contrast": 0.2,
                           "sharpness": 300.0, "colourfulness": 0.2, "warmth": 0.1, "appeal": 0.5 + n / 100,
                           "palette": [{"rgb": "#a05030", "share": 0.6}, {"rgb": "#203040", "share": 0.4}]})
        service.store.record_frames(asset, 1, {"frames": frames, "candidates": 36, "usable": 30, "rejected": {},
                                               "hero": {"time": times[-1], "path": frames[-1]["path"]}})
        service.store.set_state(media.id, st.COMPLETED)
        return media

    def test_off_state_offers_to_turn_on(self):
        self.library.set_flag(ENABLED_SETTING, False)
        window = self.make_window()
        window.show_destination("somnium")
        page = window.somnium_page
        self.assertIs(page.views.currentWidget(), page.state)
        self.assertEqual(page.state.kind, "off")
        page.state.primary.click()
        self.assertTrue(self.library.flag(ENABLED_SETTING, False))

    def test_unavailable_and_learning_states(self):
        with mock.patch(WORKER, return_value=None):
            window = self.make_window()
            window.show_destination("somnium")
            self.assertEqual(window.somnium_page.state.kind, "unavailable")
            self.assertIn("not installed", window.somnium_page.state.body.text())
        with mock.patch(WORKER, return_value=self.tmp / "somnium-worker"):
            window.somnium.store.sync(window.somnium._refs(first=True))
            window.somnium_page.reload()
            state = window.somnium_page.state
            self.assertEqual(state.kind, "learning")
            self.assertEqual(state.detail.text(), "0 of 2 titles studied")

    def test_empty_library(self):
        for folder in self.library.folders():
            self.library.remove_folder(folder.id)
        self.scan()
        window = self.make_window()
        window.show_destination("somnium")
        self.assertEqual(window.somnium_page.state.kind, "empty")
        window.somnium_page.state.primary.click()
        self.assertEqual(window.destination(), "chrysa")

    def test_overview_shows_real_frames_and_protects_spoilers(self):
        window = self.make_window()
        heat = self.study(window, "Heat", (600.0, 2400.0, 8000.0))
        self.study(window, "Tenet", (500.0, 1500.0))
        window.show_destination("somnium")
        page = window.somnium_page
        page.reload()
        self.assertIs(page.views.currentWidget(), page.overview)
        hero = page.overview.hero.slides()
        self.assertEqual({s.media_id for s in hero}, {heat.id, self.by_title("Tenet").id})
        heat_slide = next(s for s in hero if s.media_id == heat.id)
        self.assertLessEqual(heat_slide.time, 0.35 * 10000)  # unwatched: never the late hero frame
        moments = page.overview.moments.entries()
        self.assertTrue(moments)
        self.assertTrue(all(e.payload[1] <= 3500 for e in moments if e.payload[0] == heat.id))
        self.assertEqual(len(page.overview.titles.entries()), 2)
        window.somnium.set_spoiler_protection(False)
        page.reload()
        self.assertIn(8000.0, [s.time for s in page.overview.hero.slides()])

    def test_scene_explorer_from_movie_details_plays_the_selected_shot_and_hides_spoilers(self):
        from chrysa.somnium.dialogue import Cue

        window = self.make_window()
        heat = self.study(window, "Heat", (3.0, 2500.0, 8000.0))
        store = window.somnium.store
        asset = store.item(heat.id).asset_id
        store.record_shots(asset, 1, {"shots": [
            {"s": start, "e": end, "k": kind, "g": "88" * 64}
            for start, end, kind in ((0, 8, "start"), (8, 16, "cut"), (16, 5000, "fade"), (5000, 10000, "cut"))
        ]})
        store.replace_track(asset, "embedded", "2", "eng", "", [
            Cue(2, 3, "First line"), Cue(3499, 3501, "Across the limit"), Cue(5001, 5003, "Late line")
        ], 1)
        window.open_in_chrysa(heat.id)
        window.movie_page.explore.click()
        page = window.somnium_page
        view = page.scene_view
        self.assertIs(page.views.currentWidget(), view)
        entries = view.sheet.entries()
        self.assertEqual(len(entries), 2)
        self.assertEqual([entry.payload[1] for entry in entries], [0, 16])
        self.assertEqual(entries[0].detail, "First line")
        self.assertNotIn("Across the limit", entries[1].detail)
        self.assertTrue(view.reveal_button.isVisible())
        view.shots.click()
        self.assertEqual(len(view.sheet.entries()), 3)
        with mock.patch.object(window, "play_at") as play:
            view.sheet.activated.emit(view.sheet.entries()[1].payload)
            play.assert_called_once_with(heat.id, 8)
        view.reveal_button.click()
        self.assertEqual(view.sheet.entries()[-1].detail, "Late line")
        page.back()
        self.assertEqual(window.destination(), "chrysa")
        self.assertIs(window.pages.currentWidget(), window.movie_page)

    def test_scrub_bar_uses_the_cached_frame_at_or_before_the_cursor(self):
        window = self.make_window()
        heat = self.study(window, "Heat", (2.0, 6.0))
        store = window.somnium.store
        frames = store.frames_for(heat.id)
        store.record_timeline(store.item(heat.id).asset_id, 1, {"interval": 2, "samples": [
            {"t": frame.time, "path": frame.path, "q": frame.appeal} for frame in frames
        ]})
        slider = window.player._seek
        window.root.setCurrentWidget(window.player)
        window.player._show_chrome(True, animate=False)
        slider.set_timeline(window.somnium.timeline_for(heat.id))
        slider.set_maximum(20)
        x = lambda t: round(8 + t / 20 * (slider.width() - 16))
        QTest.mouseMove(slider, QPoint(x(5), 10))
        self.wait_for(lambda: slider._preview._path == frames[0].path)
        self.assertTrue(slider._preview.isVisible())
        QTest.mouseMove(slider, QPoint(x(16), 10))
        self.assertFalse(slider._preview.isVisible())

    def test_dialogue_search_lists_lines_highlights_and_plays_from_the_lead_in(self):
        from chrysa.somnium import dialogue as dl
        window = self.make_window()
        heat = self.study(window, "Heat", (600.0, 2400.0))
        store = window.somnium.store
        asset = store.item(heat.id).asset_id
        store.replace_track(asset, "embedded", "2", "eng", "", dl.parse(
            b"1\n00:10:00,000 --> 00:10:02,000\nFor me, the action is the juice.\n\n"
            b"2\n02:30:00,000 --> 02:30:02,000\nA late line about the juice.\n"), dl.VERSION)
        window.show_destination("somnium")
        page = window.somnium_page
        page.reload()
        self.assertTrue(page.search.isVisible())
        page.search.setText("the jui")
        self.wait_for(lambda: page.views.currentWidget() is page.dialogue_view)
        view = page.dialogue_view
        self.assertEqual(len(view.findChildren(type(view.first))), 1)
        self.assertIn("1 line from later in unfinished titles hidden", view.note.text())  # spoiler protection
        self.assertIn("<b>the</b> <b>juice</b>", view.first.findChildren(type(view.note))[0].text())
        with mock.patch.object(window, "play_at") as play:
            page.search.returnPressed.emit()
            play.assert_called_once_with(heat.id, 600.0 - 3.0)  # the default three-second lead-in
        self.library.set_setting("somnium_dialogue_lead_in", "8")
        with mock.patch.object(window, "play_at") as play:
            view.first.click()
            play.assert_called_once_with(heat.id, 592.0)
        window.somnium_page.reload()  # new frames arriving must not throw the results away
        self.assertIs(page.views.currentWidget(), page.dialogue_view)
        page.back()
        self.assertEqual(page.search.text(), "")
        self.assertIs(page.views.currentWidget(), page.overview)

    def test_dialogue_search_says_so_when_nothing_is_indexed_or_matches(self):
        window = self.make_window()
        self.study(window, "Heat", (600.0,))
        window.show_destination("somnium")
        page = window.somnium_page
        page.reload()
        page.search.setText("anything")
        self.wait_for(lambda: page.views.currentWidget() is page.dialogue_view)
        self.assertIn("still being read", page.dialogue_view.note.text())
        page.search.setText("")
        self.wait_for(lambda: page.views.currentWidget() is page.overview)

    def test_title_sheet_hides_later_frames_until_asked(self):
        window = self.make_window()
        heat = self.study(window, "Heat", (600.0, 2400.0, 8000.0))
        window.show_destination("somnium")
        page = window.somnium_page
        page.reload()
        page.open_title(heat.id)
        view = page.title_view
        self.assertIs(page.views.currentWidget(), view)
        self.assertEqual(view.title.text(), "Heat")
        self.assertEqual([e.detail for e in view.sheet.entries()], ["10:00", "40:00"])
        self.assertIn("1 later frame hidden", view.spoiler.text())
        self.assertIn("36 moments", view.subtitle.text())
        view.reveal.click()
        self.assertEqual(len(view.sheet.entries()), 3)
        self.library.save_progress(heat.id, 9900.0, 10000.0)  # finished: nothing is hidden any more
        page.back()
        page.open_title(heat.id)
        self.assertFalse(view.spoiler.isVisible())
        page.back()
        self.assertIs(page.views.currentWidget(), page.overview)

    def test_a_broken_somnium_database_never_blocks_chrysa(self):
        data = self.library.paths.data_dir
        (data / "somnium.db").write_bytes(b"this is not a database" * 100)
        window = self.make_window()
        self.assertIs(window.root.currentWidget(), window.browser)
        self.assertTrue(window.home.collection_grids["movies"].cards())
        window.show_destination("somnium")
        self.assertEqual(window.somnium_page.state.kind, "unavailable")
        window.show_destination("veil")
        self.assertIs(window.root.currentWidget(), window.download_page)

    def test_settings_dialog_changes_are_kept(self):
        window = self.make_window()
        dialog = SomniumSettingsDialog(window.somnium, window)
        dialog.mode.setCurrentIndex(dialog.mode.findData("idle"))
        self.assertEqual(self.library.setting(MODE_SETTING), "idle")
        dialog.spoilers.setChecked(False)
        self.assertFalse(self.library.flag(SPOILER_SETTING, True))
        dialog.enabled.setChecked(False)
        self.assertFalse(self.library.flag(ENABLED_SETTING, True))
        self.assertIn("Somnium is off", dialog.status.text())
        dialog.done(0)


if __name__ == "__main__":
    unittest.main()
