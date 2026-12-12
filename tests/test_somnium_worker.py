"""The native worker on real (synthetic, generated here) video. Skipped when the worker is not built or
ffmpeg with libx264 is missing; ``python -m chrysa.somnium.native`` builds the worker."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from chrysa.somnium.native import worker_path
from chrysa.somnium.worker import WorkerProcess
from tests.helpers import TempDirCase

WORKER = worker_path() if sys.platform == "linux" else None
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def make_clip(path: Path, seconds: int, source: str = "mandelbrot", size: str = "640x272", extra: list | None = None) -> None:
    command = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"{source}=size={size}:rate=24", "-t", str(seconds),
               *(extra or []), "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(command, check=True, capture_output=True)


def frame_at(path: Path, seconds: float, width: int, height: int) -> bytes:
    """The exact decoded frame at ``seconds`` (accurate seek, every frame decoded), as gray pixels."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{seconds:.3f}", "-i", str(path), "-frames:v", "1",
         "-vf", f"scale={width}:{height},format=gray", "-f", "rawvideo", "pipe:1"],
        check=True, capture_output=True,
    ).stdout


def jpeg_pixels(path: Path, width: int, height: int) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"scale={width}:{height},format=gray", "-f", "rawvideo", "pipe:1"],
        check=True, capture_output=True,
    ).stdout


def rec709_luma(path: Path) -> float:
    """Mean luma of a picture measured the way the worker measures it (Rec.709 weights on RGB, 0..1)."""
    rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=160:68,format=rgb24",
                          "-f", "rawvideo", "pipe:1"], check=True, capture_output=True).stdout
    total = sum(0.2126 * rgb[i] + 0.7152 * rgb[i + 1] + 0.0722 * rgb[i + 2] for i in range(0, len(rgb), 3))
    return total / (len(rgb) // 3) / 255


def difference(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a))


@unittest.skipUnless(WORKER and HAVE_FFMPEG, "somnium-worker or ffmpeg not available")
class NativeWorker(TempDirCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        cls.media_dir = Path(tempfile.mkdtemp(prefix="somnium-media-"))
        cls.clip = cls.media_dir / "zoom.mkv"
        make_clip(cls.clip, 60)
        cls.dark = cls.media_dir / "dark.mkv"  # mostly black with a short picture in the middle
        make_clip(cls.dark, 30, extra=["-vf", "geq=lum='if(between(T,12,16),lum(X,Y),0)':cb=128:cr=128"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.media_dir, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.worker = WorkerProcess([str(WORKER), "--nice", "0"])
        self.ready = self.worker.start()
        self.addCleanup(self.worker.stop)

    def run_job(self, job: dict, until=("job_done", "job_failed", "cancelled"), on_message=None, timeout=120.0):
        self.worker.send({"type": "job", **job})
        seen = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self.worker.messages.get(timeout=max(0.01, deadline - time.monotonic()))
            seen.append(message)
            if on_message:
                on_message(message)
            if message["type"] in until or message["type"] == "exit":
                return seen
        self.fail("the worker did not finish in time")

    def _cut_clip(self) -> Path:
        path = self.media_dir / "cuts.mkv"
        if not path.exists():  # three unlike pictures joined by hard cuts at 10 s and 20 s
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "mandelbrot=size=320x180:rate=24",
                 "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24", "-f", "lavfi", "-i", "smptebars=size=320x180:rate=24",
                 "-filter_complex", "[0:v]trim=0:10,setpts=PTS-STARTPTS[a];[1:v]trim=0:10,setpts=PTS-STARTPTS[b];"
                 "[2:v]trim=0:10,setpts=PTS-STARTPTS[c];[a][b][c]concat=n=3:v=1:a=0[o]", "-map", "[o]",
                 "-c:v", "libx264", "-preset", "ultrafast", "-g", "24", "-pix_fmt", "yuv420p", str(path)],
                check=True, capture_output=True)
        return path

    def test_shots_are_found_at_the_cuts_and_a_resume_gives_the_same_answer(self):
        clip = self._cut_clip()
        job = {"id": "s", "path": str(clip), "stages": ["probe", "shots"], "options": {"segment_seconds": 12}}
        seen = self.run_job(job)
        self.assertEqual(seen[-1]["type"], "job_done", seen[-1])
        result = next(m["result"] for m in seen if m["type"] == "stage_done" and m["stage"] == "shots")
        starts = [round(s["s"]) for s in result["shots"] if s["k"] != "start"]
        self.assertTrue(10 in starts and 20 in starts, result["shots"])
        for shot in result["shots"]:
            self.assertEqual(len(shot["g"]), 128)
        self.assertAlmostEqual(result["shots"][-1]["e"], 30.0, delta=0.1)
        # every shot ends where the next begins
        for a, b in zip(result["shots"], result["shots"][1:]):
            self.assertAlmostEqual(a["e"], b["s"], places=3)
        checkpoints = [m for m in seen if m["type"] == "checkpoint" and m["stage"] == "shots"]
        self.assertGreaterEqual(len(checkpoints), 2)
        # resume from the first checkpoint: the same shots come out
        probe = next(m["result"] for m in seen if m["type"] == "stage_done" and m["stage"] == "probe")
        again = self.run_job({**job, "stages": ["shots"], "probe": probe,
                              "resume": {"shots": checkpoints[0]["cursor"]}})
        result2 = next(m["result"] for m in again if m["type"] == "stage_done" and m["stage"] == "shots")
        self.assertEqual([(s["s"], s["e"], s["k"]) for s in result2["shots"]],
                         [(s["s"], s["e"], s["k"]) for s in result["shots"]])

    def test_ready_message_describes_the_worker(self):
        self.assertEqual(self.ready["protocol"], 1)
        self.assertEqual(self.ready["versions"], {"probe": 1, "frames": 1, "audio": 1, "shots": 2, "timeline": 1})
        self.assertTrue(self.ready["ffmpeg"] and self.ready["ffprobe"])

    def test_probe_frames_and_timestamps(self):
        out = self.tmp / "frames"
        before = (hashlib.sha256(self.clip.read_bytes()).hexdigest(), os.stat(self.clip).st_mtime_ns)
        seen = self.run_job({"id": "a", "path": str(self.clip), "stages": ["probe", "frames"], "output_dir": str(out),
                             "options": {"frame_count": 5, "candidates": 12, "frame_width": 480, "hero_width": 960}})
        self.assertEqual(seen[-1]["type"], "job_done", seen[-1])
        results = {m["stage"]: m["result"] for m in seen if m["type"] == "stage_done"}
        probe = results["probe"]
        self.assertAlmostEqual(probe["duration"], 60.0, delta=0.1)
        self.assertEqual((probe["width"], probe["height"]), (640, 272))
        self.assertFalse(probe["hdr"])
        frames = results["frames"]["frames"]
        self.assertTrue(1 <= len(frames) <= 5)
        self.assertEqual(results["frames"]["candidates"], 12)
        times = [f["time"] for f in frames]
        self.assertEqual(times, sorted(times))
        self.assertTrue(all(2.0 <= t <= 56.0 for t in times))  # not the first or last seconds
        hero = results["frames"]["hero"]
        self.assertTrue(Path(hero["path"]).is_file())
        self.assertEqual(hero["width"], 960)
        # Each stored picture is the frame at its reported time (closer to it than to a second either side),
        # and the same picture its measurements came from.
        w, h = 160, 68
        for frame in frames:
            picture = jpeg_pixels(Path(frame["path"]), w, h)
            self.assertAlmostEqual(rec709_luma(Path(frame["path"])), frame["luma"], delta=0.03)
            here = difference(picture, frame_at(self.clip, frame["time"], w, h))
            around = min(difference(picture, frame_at(self.clip, frame["time"] + d, w, h)) for d in (-1.0, 1.0))
            self.assertLess(here, around * 0.5, f"frame at {frame['time']}")
        # The original was only read, and nothing was written beside it.
        after = (hashlib.sha256(self.clip.read_bytes()).hexdigest(), os.stat(self.clip).st_mtime_ns)
        self.assertEqual(before, after)
        self.assertEqual(sorted(p.name for p in self.media_dir.iterdir()), ["dark.mkv", "zoom.mkv"])
        self.assertEqual({p.suffix for p in out.iterdir()}, {".jpg"})  # no .part left behind

    def test_black_frames_are_rejected(self):
        seen = self.run_job({"id": "d", "path": str(self.dark), "stages": ["frames"], "output_dir": str(self.tmp / "d"),
                             "options": {"frame_count": 4, "candidates": 10, "frame_width": 320, "hero_width": 0}})
        result = next(m["result"] for m in seen if m["type"] == "stage_done" and m["stage"] == "frames")
        self.assertGreaterEqual(result["rejected"].get("black", 0), 6)
        self.assertTrue(result["frames"])
        for frame in result["frames"]:
            self.assertTrue(12.0 <= frame["time"] <= 16.05, frame["time"])  # the picture is on screen 12 s - 16 s
            picture = jpeg_pixels(Path(frame["path"]), 64, 28)
            self.assertGreater(sum(picture) / len(picture), 40)  # and what was stored is that picture, not black

    def test_audio_measures_silence_and_level_spread(self):
        clip = self.tmp / "levels.mkv"
        make_clip(clip, 6, source="testsrc2", size="160x90", extra=[
            "-f", "lavfi", "-i", "aevalsrc='if(lt(t,2),0,if(lt(t,4),0.05,0.5))*sin(2*PI*440*t)':s=16000",
            "-c:a", "pcm_s16le", "-shortest",
        ])
        results = self.run_job({"id": "levels", "path": str(clip), "stages": ["probe", "audio"]})
        self.assertEqual(results[-1]["type"], "job_done", results[-1])
        summary = next(m["result"] for m in results if m["type"] == "stage_done" and m["stage"] == "audio")
        self.assertAlmostEqual(summary["silence"], 1 / 3, delta=0.03)
        self.assertAlmostEqual(summary["range_db"], 20, delta=2)
        self.assertAlmostEqual(summary["true_peak_db"], -6.02, delta=0.5)
        self.assertLess(summary["integrated_lufs"], -9)

    def test_timeline_samples_match_their_time_and_resume(self):
        job = {"id": "timeline", "path": str(self.clip), "stages": ["probe", "timeline"],
               "output_dir": str(self.tmp / "frames")}
        seen = self.run_job(job)
        self.assertEqual(seen[-1]["type"], "job_done", seen[-1])
        results = {m["stage"]: m["result"] for m in seen if m["type"] == "stage_done"}
        samples = results["timeline"]["samples"]
        self.assertGreater(len(samples), 25)
        self.assertTrue(all(0.0 <= f["t"] < 60.0 for f in samples))
        for frame in samples[3::10]:
            # Use the centre picture (remove the pad), then compare the reported frame to neighbours.
            picture = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", frame["path"], "-vf", "crop=224:94,scale=160:68,format=gray",
                 "-f", "rawvideo", "pipe:1"], check=True, capture_output=True,
            ).stdout
            when = frame["t"]
            here = difference(picture, frame_at(self.clip, when, 160, 68))
            nearby = min(difference(picture, frame_at(self.clip, when + d, 160, 68)) for d in (-1, 1))
            self.assertLess(here, nearby, when)
        cursor = next(m["cursor"] for m in seen if m["type"] == "checkpoint" and m["stage"] == "timeline")
        self.assertEqual(cursor["next"], 15)
        resumed = self.run_job({**job, "stages": ["timeline"], "probe": results["probe"],
                                "resume": {"timeline": cursor}})
        self.assertEqual(resumed[-1]["type"], "job_done", resumed[-1])
        after = next(m["result"] for m in resumed if m["type"] == "stage_done")
        self.assertEqual(after["samples"], samples)
        self.assertEqual({str(p) for p in (self.tmp / "frames").rglob("*.jpg")}, {f["path"] for f in samples})

    def test_cancel_then_resume_from_the_checkpoint(self):
        options = {"frame_count": 4, "candidates": 12, "frame_width": 320, "hero_width": 0}
        cursor = {}

        def cancel_at_first_checkpoint(message):
            if message["type"] == "checkpoint" and not cursor:
                cursor.update(message["cursor"])
                self.worker.send({"type": "cancel", "id": "c"})

        seen = self.run_job({"id": "c", "path": str(self.clip), "stages": ["frames"], "output_dir": str(self.tmp / "c"),
                             "options": options}, on_message=cancel_at_first_checkpoint)
        self.assertEqual(seen[-1]["type"], "cancelled")
        self.assertEqual(cursor["next"], 3)
        seen = self.run_job({"id": "c2", "path": str(self.clip), "stages": ["frames"], "output_dir": str(self.tmp / "c"),
                             "options": options, "resume": {"frames": cursor}})
        progress = [m["done"] for m in seen if m["type"] == "progress"]
        self.assertEqual(progress[0], 4)  # candidate 4 of 12: the first three were not decoded again
        self.assertEqual(seen[-1]["type"], "job_done")

    def test_pause_holds_the_job(self):
        self.worker.send({"type": "pause"})
        self.assertEqual(self.worker.messages.get(timeout=5)["type"], "paused")
        self.worker.send({"type": "job", "id": "p", "path": str(self.clip), "stages": ["probe"]})
        time.sleep(0.8)
        self.assertTrue(self.worker.messages.empty())  # nothing happens while paused
        self.worker.send({"type": "resume"})
        kinds = []
        while "job_done" not in kinds:
            kinds.append(self.worker.messages.get(timeout=30)["type"])
        self.assertIn("stage_done", kinds)

    def test_unreadable_and_missing_files_fail_cleanly(self):
        broken = self.tmp / "broken.mkv"
        with open(broken, "wb") as handle:  # what an interrupted download looks like: zeros
            handle.truncate(5 * 1024 * 1024)
        seen = self.run_job({"id": "b", "path": str(broken), "stages": ["probe", "frames"], "output_dir": str(self.tmp / "b")})
        self.assertEqual((seen[-1]["type"], seen[-1]["code"], seen[-1]["retryable"]), ("job_failed", "unsupported", False))
        seen = self.run_job({"id": "m", "path": str(self.tmp / "gone.mkv"), "stages": ["probe"]})
        self.assertEqual(seen[-1]["code"], "missing_file")
        self.assertTrue(self.worker.alive())  # one bad file never takes the worker down

    def test_protocol_errors_are_reported_not_fatal(self):
        self.worker._process.stdin.write("this is not json\n")
        self.worker._process.stdin.flush()
        self.worker.send({"type": "teleport"})
        kinds = [self.worker.messages.get(timeout=5) for _ in range(2)]
        self.assertEqual([m["code"] for m in kinds], ["bad_message", "unknown_type"])
        self.worker.send({"type": "ping", "token": 7})
        self.assertEqual(self.worker.messages.get(timeout=5), {"v": 1, "type": "pong", "token": 7})

    def test_closing_stdin_ends_the_worker(self):
        self.worker._process.stdin.close()
        self.worker._process.wait(5)
        self.assertFalse(self.worker.alive())


if __name__ == "__main__":
    unittest.main()
