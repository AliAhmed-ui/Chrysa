"""Atmosphere labels and similar-title evidence from measured features."""

import unittest

from chrysa.somnium import cinema


class CinematicProfiles(unittest.TestCase):
    def test_categories_require_evidence_and_can_overlap(self):
        self.assertEqual(cinema.atmosphere({}), [])
        self.assertEqual(cinema.atmosphere({"shot_median": 8.0}), [])
        profile = {"shot_median": 8.0, "visual_change": 0.03, "silence": 0.40, "brightness": 0.22, "warmth": -0.09}
        self.assertEqual(cinema.atmosphere(profile), ["Low-lit", "Slow Burn", "Quiet", "Cool-toned"])

    def test_similarity_reasons_are_supported_by_the_available_measurements(self):
        profile = {"brightness": 0.21, "shot_median": 8.0, "warmth": -0.1, "audio_range": 10}
        close = {"brightness": 0.22, "shot_median": 7.8, "warmth": -0.09}
        distant = {"brightness": 0.64, "shot_median": 2.0, "warmth": 0.20}
        score, reasons = cinema.similarity(profile, close, set())
        self.assertGreater(score, cinema.similarity(profile, distant, set())[0])
        self.assertTrue(reasons)
        self.assertNotIn("Comparable audio dynamics", reasons)
        self.assertEqual(cinema.similarity(profile, {"brightness": 0.21}, set()), (0.0, []))
