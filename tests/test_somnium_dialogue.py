"""SOMNIUM dialogue: subtitle parsing, FTS5 search, extraction from a real container."""
import shutil
import subprocess
import time
import unittest

from chrysa.somnium import dialogue as dl
from chrysa.somnium import store as st
from chrysa.somnium.store import MediaRef, SomniumStore
from tests.helpers import TempDirCase
from tests.test_somnium import EngineCase, probe

SRT = """1
00:00:01,000 --> 00:00:03,500
<i>You're gonna need</i> a bigger boat.

2
00:01:02,250 --> 00:01:04,000
- Smile, you son of a bitch.
- {\\an8}Hello &amp; goodbye

3
garbage line
00:02:00.5 --> 00:02:01.0
♪ la la ♪
"""

ASS = """[Script Info]
Title: x
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:05.10,0:00:07.00,Default,,0,0,0,,Say hello{\\i1}, world\\NSecond line, with comma
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,First
"""


class Parsing(unittest.TestCase):
    def test_srt_strips_markup_and_reads_times(self):
        cues = dl.parse(SRT.encode())
        self.assertEqual([c.text for c in cues], ["You're gonna need a bigger boat.",
                                                  "Smile, you son of a bitch. Hello & goodbye", "la la"])
        self.assertAlmostEqual(cues[0].start, 1.0)
        self.assertAlmostEqual(cues[1].start, 62.25)
        self.assertAlmostEqual(cues[2].start, 120.5)

    def test_vtt_without_hours(self):
        cues = dl.parse(b"WEBVTT\n\n01:02.500 --> 01:04.000\nHi there\n")
        self.assertEqual((cues[0].start, cues[0].text), (62.5, "Hi there"))

    def test_ass_is_sorted_and_keeps_commas_in_text(self):
        cues = dl.parse(ASS.encode())
        self.assertEqual([c.text for c in cues], ["First", "Say hello, world Second line, with comma"])
        self.assertAlmostEqual(cues[1].start, 5.1)

    def test_encodings(self):
        self.assertEqual(dl.parse("1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode("utf-16"))[0].text, "Café")
        self.assertEqual(dl.parse("1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode("cp1252"))[0].text, "Café")
        self.assertEqual(dl.parse(b"\xef\xbb\xbf1\n00:00:01,000 --> 00:00:02,000\nOK\n")[0].text, "OK")

    def test_nonsense_gives_no_cues(self):
        self.assertEqual(dl.parse(b"\x00\x01\x02 not a subtitle"), [])

    def test_search_text_is_never_fts_syntax(self):
        self.assertEqual(dl.fts_query("bigger boa"), '"bigger" AND "boa"*')
        self.assertEqual(dl.fts_query("bigger boat "), '"bigger" AND "boat"')
        self.assertEqual(dl.fts_query('"bigger boat" gonna'), '"bigger boat" AND "gonna"*')
        self.assertEqual(dl.fts_query('AND OR NEAR( * " -'), '"AND" AND "OR" AND "NEAR"*')  # words, not operators
        self.assertIsNone(dl.fts_query("  ?! "))


class Index(TempDirCase):
    def setUp(self):
        super().setUp()
        self.store = SomniumStore(self.tmp / "somnium.db", self.tmp / "frames")
        self.addCleanup(self.store.close)
        self.store.sync([MediaRef(1, "/m/jaws.mkv", 1, 1.0, "movie", "Jaws"),
                         MediaRef(2, "/m/heat.mkv", 1, 1.0, "movie", "Heat")])
        self.assets = {}
        for media_id, fp in ((1, "fp-jaws"), (2, "fp-heat")):
            self.assets[media_id] = self.store.record_probe(media_id, probe(fp), 1)

    def search(self, match):
        return self.store.dialogue_search(match)[0]

    def put(self, media_id, text, ref="2", language="eng", kind="embedded"):
        self.store.replace_track(self.assets[media_id], kind, ref, language, "", dl.parse(text.encode()), dl.VERSION)

    def test_search_finds_words_phrases_and_prefixes_with_the_moment(self):
        self.put(1, SRT)
        self.put(2, "1\n00:10:00,000 --> 00:10:02,000\nThe boat is leaving.\n")
        hits = self.search(dl.fts_query("bigger boa"))
        self.assertEqual([(h.title, round(h.start, 2)) for h in hits], [("Jaws", 1.0)])
        self.assertEqual({h.title for h in self.search(dl.fts_query("boat"))}, {"Jaws", "Heat"})
        self.assertEqual(len(self.search(dl.fts_query('"bigger boat"'))), 1)
        self.assertEqual(self.search(dl.fts_query('"boat bigger"')), [])
        self.assertEqual(self.search(dl.fts_query("cafe"))[:1], [])

    def test_accents_are_ignored_and_one_line_in_two_tracks_is_one_hit(self):
        self.put(1, "1\n00:00:05,000 --> 00:00:06,000\nUn café, s'il vous plaît\n", ref="2")
        self.put(1, "1\n00:00:05,200 --> 00:00:06,000\nUn café, s'il vous plaît\n", ref="/m/jaws.srt", kind="external")
        self.assertEqual(len(self.search(dl.fts_query("cafe"))), 1)

    def test_restoring_a_track_replaces_its_cues(self):
        self.put(1, SRT)
        self.put(1, "1\n00:00:01,000 --> 00:00:02,000\nCompletely different\n")
        self.assertEqual(self.search(dl.fts_query("boat")), [])
        self.assertEqual(len(self.search(dl.fts_query("different"))), 1)
        self.assertEqual(len(self.store.tracks_for(self.assets[1])), 1)

    def test_scene_excerpts_survive_migration_and_exclude_other_tracks(self):
        self.put(1, SRT)
        self.put(2, "1\n00:00:01,000 --> 00:00:02,000\nOther movie\n")
        self.put(1, "1\n00:00:01,000 --> 00:00:02,000\nUne autre langue\n", ref="3", language="fra")
        con = self.store.connection()
        con.execute("DROP TABLE subtitle_ranges")
        con.execute("PRAGMA user_version = 3")
        self.store._migrate()
        self.assertEqual(self.store.excerpts_for(1), dl.parse(SRT.encode()))
        self.assertEqual([cue.text for cue in self.store.excerpts_for(2)], ["Other movie"])
        self.put(1, "1\n00:00:01,000 --> 00:00:02,000\nA different English line\n")
        self.assertEqual([cue.text for cue in self.store.excerpts_for(1)], ["A different English line"])

    def test_clearing_the_cache_forgets_dialogue(self):
        self.put(1, SRT)
        self.store.clear_cache()
        self.assertEqual(self.search(dl.fts_query("boat")), [])

    def test_search_is_fast_on_a_library_sized_index(self):
        lines = "\n".join(f"{i}\n{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d},000 --> {i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d},900\n"
                          f"line number {i} with some ordinary words {i * 7919 % 1000}\n" for i in range(1500))
        self.store.sync([MediaRef(100 + k, f"/m/{k}.mkv", 1, 1.0, "movie", f"T{k}") for k in range(300)])
        for k in range(300):  # ~300 titles x 1500 cues = 450k cues
            asset = self.store.record_probe(100 + k, probe(f"fp{k}"), 1)
            self.store.replace_track(asset, "embedded", "2", "eng", "", dl.parse(lines.encode()), 1)
        for query, broad in (("ordinary wor", True), ("number 777", False), ('"some ordinary"', True)):
            t = time.perf_counter()
            hits, was_broad = self.store.dialogue_search(dl.fts_query(query))
            self.assertLess(time.perf_counter() - t, 0.05, query)
            self.assertEqual((was_broad, bool(hits)), (broad, True), query)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Extraction(TempDirCase):
    def test_reads_an_embedded_track_and_a_sidecar_file(self):
        srt = self.tmp / "in.srt"
        srt.write_text(SRT)
        video = self.media / "clip.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=3", "-i", str(srt),
                        "-map", "0", "-map", "1", "-c:v", "libx264", "-c:s", "srt", "-metadata:s:s:0", "language=eng",
                        str(video)], check=True)
        (self.media / "clip.srt").write_text(SRT)
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "stream=index",
                              "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True).stdout.split()
        fake_probe = {"subtitles": [{"index": int(out[0]), "codec": "subrip", "language": "eng", "title": "", "text": True},
                                    {"index": 9, "codec": "hdmv_pgs_subtitle", "language": "eng", "title": "", "text": False}]}
        sources = dl.sources_for(str(video), fake_probe)
        self.assertEqual([s.kind for s in sources], ["embedded", "external"])  # the bitmap track is skipped
        for source in sources:
            cues = dl.read_cues(str(video), source)
            self.assertEqual(cues[0].text, "You're gonna need a bigger boat.")


class EngineStage(EngineCase):
    def test_a_sidecar_subtitle_is_indexed_after_the_worker_and_a_missing_one_does_not_block(self):
        refs = self.make_media(2)
        (self.tmp / "film1.srt").write_text(SRT)
        engine = self.engine()
        engine.start()
        engine.sync(refs)
        self.wait(lambda: self.store.counts()["completed"] == 2)
        hits, _ = self.store.dialogue_search(dl.fts_query("bigger boat"))
        self.assertEqual([h.media_id for h in hits], [1])
        self.assertIn(("dialogue", 1), self.events)

    def test_titles_analysed_before_dialogue_existed_are_queued_once(self):
        refs = self.make_media(1)
        self.store.sync(refs)
        asset = self.store.record_probe(1, probe("fp-old"), 1)
        self.store.set_state(1, st.COMPLETED)
        self.assertEqual(self.store.requeue_missing_stage("dialogue", dl.VERSION), 1)
        self.assertEqual(self.store.item(1).state, st.PARTIAL)
        self.store.mark_stage(asset, "dialogue", dl.VERSION)
        self.store.set_state(1, st.COMPLETED)
        self.assertEqual(self.store.requeue_missing_stage("dialogue", dl.VERSION), 0)


class ShotsStage(EngineCase):
    def test_shots_are_stored_with_signatures_and_a_backlog_title_is_requeued_alone(self):
        engine = self.engine()
        engine.start()
        engine.sync(self.make_media(2))
        self.wait(lambda: self.store.counts()["completed"] == 2)
        shots = self.store.shots_for(1)
        self.assertEqual([(s.start, s.end, s.kind) for s in shots],
                         [(0.0, 100.0, "start"), (100.0, 250.0, "cut"), (250.0, 600.0, "dissolve")])
        self.assertEqual(shots[0].signature, bytes([0x80]) * 64)
        self.assertIn(("shots", 1), self.events)
        # Titles analysed before the stage existed come back one at a time, only when nothing else waits.
        asset = self.store.item(1).asset_id
        with self.store.transaction() as tx:
            tx.execute("DELETE FROM stages WHERE asset_id = ? AND stage = 'shots'", (asset,))
            tx.execute("DELETE FROM stages WHERE stage = 'shots' AND asset_id = ?", (self.store.item(2).asset_id,))
        self.assertEqual(self.store.requeue_missing_stage("shots", 1, limit=1), 1)
        self.assertEqual(sorted(i.state for i in self.store.items()), ["completed", "partial"])


if __name__ == "__main__":
    unittest.main()
