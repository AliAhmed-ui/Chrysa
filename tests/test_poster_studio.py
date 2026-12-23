"""Somnium ▸ Posters: frame judging, crop search, art direction, the pipeline on a real (generated) video,
and the Posters view inside SOMNIUM."""

import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

from tests.helpers import MB, make_tree  # noqa: E402

try:
    from PyQt6.QtGui import QFontDatabase, QGuiApplication  # noqa: F401
    from PyQt6.QtWidgets import QApplication

    from chrysa.somnium import poster_art as pa
    from chrysa.somnium import poster_studio as ps
    from tests import test_somnium_ui as somnium_ui

    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False
    somnium_ui = None

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def scene(width=480, height=200, background=(90, 100, 110), seed=1):
    """A softly textured plain background (film grain, not flat digital colour)."""
    rng = np.random.default_rng(seed)
    image = np.empty((height, width, 3), np.float32)
    image[:] = background
    image += rng.normal(0, 3, (height, width, 1))
    return image


def disk(image, cx, cy, r, colour, edge=True):
    h, w = image.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]
    inside = (xs - cx) ** 2 + (ys - cy) ** 2 <= r * r
    image[inside] = colour
    if edge:  # fine detail inside the subject, as an in-focus subject has
        stripes = inside & (((xs + ys) // 3) % 2 == 0)
        image[stripes] = np.array(colour) * 0.75
    return image


def to8(image):
    return np.clip(image, 0, 255).astype(np.uint8)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class Judging(unittest.TestCase):
    def test_a_compact_subject_is_kept_inside_the_poster_crop(self):
        image = to8(disk(scene(), 360, 95, 38, (220, 120, 40)))
        look = ps.measure(image)
        crop = ps.best_crop(look, ps.POSTER)
        x, y, w, h = crop.rect
        self.assertLess(x, 360 / 480)
        self.assertGreater(x + w, 360 / 480)
        self.assertAlmostEqual(w * 480 / (h * 200), 2 / 3, delta=0.04)
        self.assertGreater(crop.parts["retained"], 0.9)

    def test_motion_blur_is_rejected_and_the_sharp_frame_kept(self):
        sharp = disk(scene(seed=2), 240, 100, 60, (230, 210, 180))
        for x in range(30, 450, 40):  # structure across the frame, in both directions
            sharp[:, x:x + 3] = 30
        for y in range(20, 190, 30):
            sharp[y:y + 3] = 200
        blurred = sharp.copy()
        kernel = np.ones(25) / 25
        for row in range(blurred.shape[0]):
            for c in range(3):
                blurred[row, :, c] = np.convolve(blurred[row, :, c], kernel, "same")
        sharp_look, blurred_look = ps.measure(to8(sharp)), ps.measure(to8(blurred))
        # Judged against the title's typical sharpness, as the pipeline does.
        typical = 0.25
        self.assertEqual(ps.judge(sharp_look, 0.4, typical)[0], "")
        self.assertEqual(ps.judge(blurred_look, 0.4, typical)[0], "soft or motion blurred")
        self.assertGreater(blurred_look.stats["blur"], sharp_look.stats["blur"] + 0.3)

    def test_burned_in_subtitles_are_detected(self):
        image = scene(background=(70, 80, 90))
        image = disk(image, 240, 80, 50, (180, 140, 110))
        for x in range(150, 330, 7):  # a line of lettering: thin white strokes with dark outlines
            image[160:176, x:x + 2] = 250
            image[160:176, x + 2:x + 3] = 10
        self.assertEqual(ps.judge(ps.measure(to8(image)), 0.4)[0], "burned-in text")

    def test_a_dark_frame_with_structure_is_kept_and_an_empty_one_rejected(self):
        dark = scene(background=(14, 14, 16), seed=3)
        dark = disk(dark, 300, 100, 45, (60, 52, 48))       # a dim figure against the night
        dark[40:44, 40:440] = 70                             # a rim of light
        empty = scene(background=(12, 12, 13), seed=4)
        self.assertEqual(ps.judge(ps.measure(to8(dark)), 0.12)[0], "")
        self.assertNotEqual(ps.judge(ps.measure(to8(empty)), 0.12)[0], "")

    def test_variety_prefers_a_different_composition_over_a_near_copy(self):
        def candidate(time, image, score, shot):
            c = ps.Candidate(time, ps.measure(to8(image)), shot=shot)
            c.score, c.character = score, "medium"
            return c

        base = disk(scene(), 160, 100, 50, (200, 90, 40))
        copy = disk(scene(seed=9), 164, 100, 50, (200, 90, 40))
        other = disk(scene(background=(30, 60, 120), seed=5), 350, 60, 25, (240, 240, 230))
        chosen = ps.diversify([candidate(100, base, 0.90, 1), candidate(101.5, copy, 0.89, 1),
                               candidate(900, other, 0.80, 7)], 2, 0.5)
        self.assertEqual([c.time for c in chosen], [100, 900])

    def test_titles_are_cleaned_and_sizes_are_labelled_honestly(self):
        self.assertEqual(ps.clean_title("The Hunger Games Sunrise on the Reaping 1080"),
                         "The Hunger Games Sunrise on the Reaping")
        self.assertEqual(ps.clean_title("Blade Runner 2049"), "Blade Runner 2049")
        sizes = ps.export_sizes(ps.WALLPAPER, (248, 0, 1424, 800))
        self.assertEqual(sizes[0], (1424, 800, "Native resolution"))
        self.assertIn((1920, 1080, "Upscaled 1.3× from 1424 × 800"), sizes)
        self.assertNotIn(3840, [w for w, _, _ in sizes[:2]])
        poster = ps.export_sizes(ps.POSTER, (0, 0, 2000, 3000))
        self.assertIn((1000, 1500, "Downscaled from the source"), poster)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class ArtDirection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QApplication(["chrysa-tests"])
        for font in (Path(__file__).resolve().parents[1] / "assets" / "fonts").iterdir():
            if font.suffix in (".ttf", ".otf"):
                QFontDatabase.addApplicationFont(str(font))

    def pick(self, image, zone):
        return ps.Pick(10.0, (0, 0, image.shape[1], image.shape[0]), 0.8, zone, "medium",
                       {"contrast": 0.15, "colourful": 0.2}, {}, image)

    def test_open_sky_carries_a_headline_clear_of_the_subject(self):
        image = scene(600, 900, background=(150, 170, 190))
        image[600:] = (60, 50, 45)
        image = to8(disk(image, 300, 640, 120, (190, 130, 100)))
        zone = ps.Zone("top", (0.08, 0.04, 0.84, 0.26), 0.8, 0.65, 0.02)
        layout = pa.design(image, self.pick(image, zone), pa.Credits("Heat", 1995), ps.POSTER)
        self.assertEqual(layout.kind, "headline")
        x, y, w, h = layout.box
        self.assertLess(y + h, 0.5)                                       # in the sky, above the subject
        self.assertGreaterEqual(pa.contrast(layout.colour, (150, 170, 190)), 3.0)
        rendered = pa.compose(image, layout, (1000, 1500))
        self.assertEqual((rendered.width(), rendered.height()), (1000, 1500))
        plain = pa.compose(image, None, (1000, 1500))
        self.assertNotEqual(rendered, plain)

    def test_a_frame_without_room_stays_text_free(self):
        rng = np.random.default_rng(1)
        busy = to8(rng.uniform(0, 255, (900, 600, 3)))
        zone = ps.Zone("top", (0.08, 0.04, 0.84, 0.26), 0.05, 0.5, 0.3)
        layout = pa.design(busy, self.pick(busy, zone), pa.Credits("Heat", 1995), ps.POSTER)
        self.assertFalse(layout.has_type)


def make_video(path: Path, seconds: int = 24) -> None:
    """A small real video: a slowly moving, textured shape on a graded background, with a hard cut."""
    graph = (f"color=c=0x2a3440:s=640x272:d={seconds}:r=24,format=yuv420p,"
             "drawbox=x=420:y=60:w=110:h=160:color=0xd08040@1:t=fill:enable='lt(t,12)',"
             "drawbox=x=440:y=80:w=24:h=120:color=0x702810@1:t=fill:enable='lt(t,12)',"
             "drawbox=x=90:y=40:w=150:h=150:color=0xe8e0c8@1:t=fill:enable='gte(t,12)',"
             "drawbox=x=120:y=70:w=90:h=90:color=0x30485a@1:t=fill:enable='gte(t,12)',noise=alls=6:allf=t")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", graph, "-pix_fmt", "yuv420p",
                    "-c:v", "libx264", "-g", "24", str(path)], check=True, timeout=120)


@unittest.skipUnless(HAVE_QT and FFMPEG, "PyQt6 or ffmpeg not installed")
class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QApplication(["chrysa-tests"])
        cls.dir = Path(tempfile.mkdtemp(prefix="chrysa-posters-"))
        cls.video = cls.dir / "clip.mp4"
        make_video(cls.video)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_a_title_yields_framed_picks_decoded_from_the_original(self):
        stages = []
        outcome = ps.generate(ps.Request(1, str(self.video), ps.POSTER, count=3), ps.Hints(),
                              progress=lambda text, share: stages.append(share), budget=lambda: 2)
        self.assertEqual((outcome.source.width, outcome.source.height), (640, 272))
        self.assertTrue(outcome.picks)
        for pick in outcome.picks:
            x, y, w, h = pick.crop
            self.assertAlmostEqual(w / h, 2 / 3, delta=0.02)
            self.assertEqual(pick.image.shape[:2], (h, w))           # native-resolution crop, not a thumbnail
            self.assertLessEqual(x + w, 640)
        self.assertEqual(stages[-1], 1.0)
        target = self.dir / "export.png"
        self.assertTrue(pa.export(outcome.source, outcome.picks[0], None, (400, 600), str(target)))
        self.assertTrue(target.stat().st_size > 1000)

    def test_a_scene_is_sampled_around_the_chosen_moment_and_another_selection_avoids_repeats(self):
        request = ps.Request(1, str(self.video), ps.WALLPAPER, scene=(10.0, 12.0), count=2)
        first = ps.generate(request, ps.Hints(), budget=lambda: 2)
        self.assertTrue(first.picks)
        self.assertTrue(all(10.0 - 12 <= pick.time <= 12.0 + 12 for pick in first.picks))
        again = ps.generate(request, ps.Hints(), budget=lambda: 2, previous=first)
        shown = {round(p.time, 1) for p in first.picks}
        self.assertFalse(shown & {round(p.time, 1) for p in again.picks})

    def test_cancelling_stops_the_work(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ps.Cancelled):
            ps.generate(ps.Request(1, str(self.video), ps.POSTER), ps.Hints(), cancel, budget=lambda: 1)

    def test_an_unreadable_file_is_reported(self):
        broken = self.dir / "broken.mp4"
        broken.write_bytes(b"\0" * 4096)
        outcome = ps.generate(ps.Request(1, str(broken), ps.POSTER), ps.Hints())
        self.assertEqual(outcome.picks, [])
        self.assertIn("could not be read", outcome.message)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class PostersView(somnium_ui.QtCase if HAVE_QT else unittest.TestCase):
    study = somnium_ui.Destination.study if HAVE_QT else None

    def setUp(self):
        super().setUp()
        make_tree(self.media, {"Heat (1995) [1080p]/Heat.1995.1080p.mp4": 2 * 1024 * MB})
        self.durations.update({"Heat.1995.1080p.mp4": 10000.0})
        self.scan()

    def fake_outcome(self, window, media):
        image = to8(disk(scene(400, 600, background=(150, 170, 190)), 200, 420, 90, (190, 130, 100)))
        source = ps.Source(media.path, 1920, 800, 10000.0)
        zone = ps.Zone("top", (0.08, 0.04, 0.84, 0.26), 0.8, 0.65, 0.02)
        picks = [ps.Pick(t, (100, 0, 400, 600), 0.8, zone, "medium", {"contrast": 0.1, "colourful": 0.2}, {}, image)
                 for t in (1200.0, 2400.0, 3300.0)]
        return ps.Outcome(source, picks, examined=48, rejected={"soft or motion blurred": 3})

    def test_posters_live_in_somnium_and_generate_save_and_return(self):
        window = self.make_window()
        heat = self.study(window, "Heat", (3.0, 2500.0, 8000.0))
        window.show_destination("somnium")
        page = window.somnium_page
        self.assertTrue(any(b.text() == "Posters" for b in page.bar.findChildren(type(page.poster_view.another))))
        page.open_posters(heat.id)
        view = page.poster_view
        self.assertIs(page.views.currentWidget(), view)
        self.assertEqual(view.title_box.currentData(), ("movie", heat.id))
        self.assertFalse(page.search.isVisible())

        started = []

        class FakeJob:
            def __init__(self, request, hints, credits, playing, previous, parent):
                started.append((request, credits, previous))
                self.cancel = threading.Event()
                from PyQt6.QtCore import QObject, pyqtSignal

                class Signals(QObject):
                    progressed = pyqtSignal(str, float)
                    finishedJob = pyqtSignal(object, object, str)
                self._signals = Signals()
                self.progressed, self.finishedJob = self._signals.progressed, self._signals.finishedJob

            def start(self):
                pass

        with mock.patch("chrysa.ui_apple.somnium_posters.PosterJob", FakeJob):
            view.generate_button.click()
            request, credits, previous = started[-1]
            self.assertEqual((request.media_id, request.fmt, request.scene), (heat.id, ps.POSTER, None))
            self.assertEqual((credits.title, credits.year), ("Heat", 1995))
            self.assertIsNotNone(request.limit)           # unwatched: spoiler protection limits the scan
            outcome = self.fake_outcome(window, heat)
            from chrysa.ui_apple.somnium_posters import design

            view._job.finishedJob.emit(outcome, [design(p, credits, ps.POSTER) for p in outcome.picks], "")
        self.assertEqual(len(view.gallery.tiles), 3)
        self.assertIn("3 compositions chosen from 48 frames", view.status.text())
        self.assertTrue(view.another.isVisible())
        self.assertEqual(view.artworks[0].layout.kind, "headline")

        from chrysa.ui_apple.somnium_posters import PosterPreview

        preview = PosterPreview(view, 0)
        self.assertTrue(preview.typography.isChecked())
        target = str(self.tmp / "Heat poster.png")
        with mock.patch("chrysa.ui_apple.somnium_posters.QFileDialog.getSaveFileName", return_value=(target, "")), \
                mock.patch("chrysa.somnium.poster_art.export", return_value=True) as export:
            preview.save.click()
            self.wait_for(lambda: preview._job is None)
        args = export.call_args.args
        self.assertEqual(args[3], (1000, 1500))
        self.assertEqual(args[4], target)
        self.assertTrue(args[2].has_type)
        preview.typography.setChecked(False)
        self.assertIsNone(preview._layout())                # text-free export
        preview.close()
        self.assertIsNone(self.library.media(heat.id).cover_path)   # library artwork untouched

        page.back()
        self.assertIs(page.views.currentWidget(), page.overview)

    def test_create_poster_from_a_scene_opens_posters_with_the_scene_preselected(self):
        window = self.make_window()
        heat = self.study(window, "Heat", (3.0, 2500.0, 8000.0))
        store = window.somnium.store
        store.record_shots(store.item(heat.id).asset_id, 1, {"shots": [
            {"s": s, "e": e, "k": "cut", "g": g * 64} for s, e, g in ((0, 8, "10"), (8, 16, "80"), (16, 30, "f0"))]})
        window.show_destination("somnium")
        page = window.somnium_page
        page.open_scenes(heat.id)
        self.assertEqual(page.scene_view.ends[8], 16)
        with mock.patch("chrysa.ui_apple.somnium_posters.PosterView.generate") as generate:
            page.open_posters(heat.id, (8, page.scene_view.ends[8]))
            generate.assert_called_once()
        view = page.poster_view
        self.assertEqual(view.scene, (8, 16))
        self.assertTrue(view.scene_label.isVisible())
        self.assertIn("0:08", view.scene_label.text())
        page.back()
        self.assertIs(page.views.currentWidget(), page.scene_view)


if __name__ == "__main__":
    unittest.main()
