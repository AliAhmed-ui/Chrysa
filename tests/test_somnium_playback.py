"""Playback decisions, skip evidence and durable personal data."""

from chrysa.models import Media
from chrysa.somnium import curator, playback, skip_segments
from chrysa.somnium.dialogue import Cue
from chrysa.somnium.store import MediaRef, Shot, SomniumStore
from tests.helpers import TempDirCase


class PlaybackIntelligence(TempDirCase):
    def test_smart_resume_rewinds_a_long_interruption_only(self):
        self.assertEqual(playback.resume_at(70, 200, 210, 8), 70)
        self.assertEqual(playback.resume_at(70, 200, 601, 8), 62)
        self.assertEqual(playback.resume_at(5, 200, 601, 8), 5)

    def test_chapters_put_the_viewer_on_detected_boundaries(self):
        shots = [Shot(i, t, t + 4, "cut", b"") for i, t in enumerate((0, 135, 270, 315, 445, 800))]
        self.assertEqual(playback.generated_chapters(shots, 900), [0.0, 135, 315, 445])

    def test_recap_requires_an_announcement_and_multiple_matching_shots(self):
        start = [Shot(i, 3.0 * i, 3.0 * (i + 1), "cut", bytes([0] * 16 + [48 * i] * 48)) for i in range(5)]
        previous = [Shot(i, shot.start + 120, shot.end + 120, shot.kind, shot.signature)
                    for i, shot in enumerate(start)]
        cues = [Cue(0, 1, "Previously on Chrysa Test")]
        self.assertEqual(skip_segments.recap(cues, start, previous, (20, 40)), (0.0, 15.0))
        self.assertIsNone(skip_segments.recap([], start, previous, None))
        self.assertIsNone(skip_segments.recap(cues, start, previous[:3], None))

    def test_skip_credits_preserves_post_credit_scenes(self):
        chapters = [{"title": "End Credits", "start": 620, "end": 680},
                    {"title": "Post-Credits Scene", "start": 680, "end": 705},
                    {"title": "Final Credits", "start": 705, "end": 750}]
        self.assertEqual(skip_segments.credits(chapters, 750), [(620, 680), (705, None)])
        self.assertEqual(skip_segments.credits([{"title": "Chapter 6", "start": 620, "end": 750}], 750), [])

    def test_credit_caption_requires_visual_evidence_and_a_later_boundary(self):
        black_and_white = bytes([246] + [0] * 14 + [68] + [30] * 48)
        cards = [Shot(1, 610, 680, "cut", black_and_white), Shot(2, 680, 720, "cut", bytes([180] * 64))]
        cue = Cue(620, 621, "[credits rolling]")
        self.assertEqual(skip_segments.credit_card([cue], cards, 750), (620, 680))
        self.assertIsNone(skip_segments.credit_card([], cards, 750))
        self.assertIsNone(skip_segments.credit_card([cue], cards[:1], 750))

    def test_cache_clearing_preserves_favourites_and_feedback(self):
        store = SomniumStore(self.tmp / "somnium.db", self.tmp / "frames")
        self.addCleanup(store.close)
        store.sync([MediaRef(1, "/test.mkv", 100, 1.0, "movie", "Test")])
        moment = store.save_moment(1, "/test.mkv", 10, 25, "A scene", "A note")
        store.set_feedback(1, 1)
        store.save_session(1, 123, 900)
        store.clear_cache()
        self.assertEqual([(m.id, m.time, m.note) for m in store.favourite_moments()], [(moment, 10, "A note")])
        self.assertEqual(store.curator_feedback(), {1: 1})
        self.assertEqual(store.curator_sessions(0), {1: [(123.0, 900.0)]})
        store.clear_preferences()
        self.assertFalse(store.curator_feedback())
        self.assertEqual(len(store.favourite_moments()), 1)

    def test_curator_uses_real_similarity_and_explicitly_excludes_a_dislike(self):
        titles = []
        for index in range(1, 4):
            file = self.tmp / f"title-{index}.mkv"
            file.touch()
            titles.append(Media(index, str(file), "movie", f"Film {index}", duration=6000))
        profiles = {title.id: {"brightness": 0.27, "shot_median": 5.0, "warmth": -0.09} for title in titles}
        matches = curator.recommend(titles, profiles, {1: 1, 3: -1}, {}, curator.COLLECTIONS[0],
                                    1_000_000, 0, lambda _id, profile: [])
        self.assertEqual([media.id for media, _ in matches], [2])
        self.assertIn("Film 1", matches[0][1])
