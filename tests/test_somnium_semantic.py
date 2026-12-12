"""Local visual indexing, result diversity and opt-in model boundaries."""

from threading import Event
from unittest import mock

import numpy as np

from chrysa.somnium import clip, semantic
from chrysa.somnium.store import MediaRef, SomniumStore, TimelineFrame
from tests.helpers import TempDirCase


def embedding(first, second):
    vector = np.zeros(512, dtype="<f2")
    vector[:2] = (first, second)
    return vector.tobytes()


class VisualIndex(TempDirCase):
    def setUp(self):
        super().setUp()
        self.store = SomniumStore(self.tmp / "somnium.db", self.tmp / "frames")
        self.addCleanup(self.store.close)
        self.assets = {}
        self.store.sync([MediaRef(i, f"/title-{i}.mkv", 1, 1, "movie", f"Title {i}") for i in (1, 2)])
        for media_id in (1, 2):
            self.assets[media_id] = self.store.record_probe(media_id, {"fingerprint": f"test-{media_id}"}, 1)
        self.image = self.tmp / "frame.jpg"
        self.image.touch()

    def test_rank_excludes_hidden_frames_and_keeps_distinct_moments(self):
        vectors = ((5.0, 1.0, 0.0), (6.0, 0.99, 0.1), (42.0, 0.98, 0.2), (60.0, 0.0, 1.0))
        self.store.record_embeddings(self.assets[1], clip.VERSION, [
            (time, str(self.image), embedding(x, y)) for time, x, y in vectors
        ])
        self.store.record_embeddings(self.assets[2], clip.VERSION, [(5.0, str(self.image), embedding(0.96, 0.28))])
        with mock.patch.object(clip, "encode", return_value=embedding(1.0, 0.0)):
            matches = semantic.search(self.store, self.tmp, "night", Event(), lambda _id, time: time < 30.0)
        self.assertEqual([(hit.media_id, hit.time) for hit in matches], [(1, 5.0), (2, 5.0)])
        self.store.clear_cache()
        self.assertEqual(self.store.embeddings(clip.VERSION).fetchall(), [])

    def test_index_spreads_the_frame_budget_and_links_vectors_to_sample_times(self):
        frames = [TimelineFrame(i * 2.0, str(self.image), (i % 7) / 7.0) for i in range(250)]
        self.store.record_timeline(self.assets[1], 1, {"interval": 2, "samples": [
            {"t": sample.time, "path": sample.path, "q": sample.appeal} for sample in frames
        ]})
        with mock.patch.object(clip, "encode", return_value=embedding(1.0, 0.0) * semantic.MAX_FRAMES) as encode:
            results = semantic.index(self.store, 1, self.tmp, Event(), 1)
        self.assertEqual(len(results), semantic.MAX_FRAMES)
        self.assertLess(results[0][0], 10)
        self.assertGreater(results[-1][0], 490)
        self.assertEqual(len(encode.call_args.args[2]), semantic.MAX_FRAMES)

    def test_missing_model_does_not_start_inference_or_download(self):
        self.assertFalse(clip.ready(self.tmp))
        with mock.patch.object(clip, "run") as process:
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                clip.encode(self.tmp, "text", "night", Event())
        process.assert_not_called()
