"""Transcription timing, file formats and persistent requests."""

import json
import wave

from chrysa.somnium import dialogue, transcription
from chrysa.somnium.store import MediaRef, SomniumStore
from tests.helpers import TempDirCase


class Transcription(TempDirCase):
    def test_leading_silence_is_trimmed_and_exact_offset_is_retained(self):
        file = self.tmp / "padded.wav"
        with wave.open(str(file), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x00\x00" * 16000 + b"\x00\x10" * 16000)
        self.assertAlmostEqual(transcription._trim_silence(file), 0.92)
        with wave.open(str(file), "rb") as audio:
            self.assertEqual(audio.getnframes(), 17280)

    def test_audio_chunk_offsets_and_exports(self):
        track = self.tmp / "out.json"
        track.write_text(json.dumps({"result": {"language": "en"}, "transcription": [
            {"offsets": {"from": 300, "to": 1900}, "text": "previous chunk"},
            {"offsets": {"from": 2100, "to": 3910}, "text": " New line "},
        ]}))
        language, cues = transcription._read_chunk(track, 58.0, 60.0, 120.0, 150.0)
        self.assertEqual(language, "en")
        self.assertEqual(len(cues), 1)
        self.assertAlmostEqual(cues[0].start, 60.1)
        for vtt in (False, True):
            decoded = dialogue.parse(transcription.subtitle_text(cues, vtt).encode())
            self.assertAlmostEqual(decoded[0].start, 60.1)
            self.assertEqual(decoded[0].text, "New line")

    def test_cancelled_request_keeps_its_last_checkpoint_for_an_explicit_resume(self):
        store = SomniumStore(self.tmp / "somnium.db", self.tmp / "frames")
        self.addCleanup(store.close)
        store.sync([MediaRef(1, "/test.mkv", 100, 1.0, "movie", "Test")])
        asset = store.record_probe(1, {"fingerprint": "test", "duration": 150}, 1)
        self.assertTrue(store.queue_transcription(1, transcription.VERSION))
        store.save_checkpoint(asset, transcription.STAGE, transcription.VERSION, {"next": 60.0})
        store.cancel_transcription(asset)
        store.save_checkpoint(asset, transcription.STAGE, transcription.VERSION, {"next": 120.0})
        self.assertIsNone(store.queued_transcription())
        store.queue_transcription(1, transcription.VERSION)
        self.assertEqual(store.cursor(asset, transcription.STAGE, transcription.VERSION), {"next": 60.0})
