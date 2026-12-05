"""Somnium's core without a display: the intelligence database, the resource policy, the worker protocol
and the coordinator (driven by tests/fake_worker.py, so crashes and hangs can be staged on purpose)."""

import hashlib
import json
import os
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from chrysa.somnium import engine as engine_module
from chrysa.somnium import store as st
from chrysa.somnium.engine import Engine
from chrysa.somnium.resources import GB, Latch, Policy, Snapshot, _find_cpu_temperature, _power
from chrysa.somnium.store import MediaRef, SomniumStore
from chrysa.somnium.worker import PROTOCOL, decode, encode
from tests.helpers import TempDirCase

FAKE = Path(__file__).with_name("fake_worker.py")


def ref(media_id, path, size=100, mtime=1.0, kind="movie", title=None, priority=0):
    return MediaRef(media_id, str(path), size, mtime, kind, title or f"Title {media_id}", priority)


def probe(fingerprint, size=100, duration=600.0):
    return {"fingerprint": fingerprint, "size": size, "duration": duration, "width": 1920, "height": 800,
            "video_codec": "h264", "hdr": False, "subtitles": [], "audio": [], "chapters": []}


def frames_result(directory, times=(10.0, 20.0)):
    directory.mkdir(parents=True, exist_ok=True)
    frames = []
    for t in times:
        path = directory / f"f{int(t * 1000):09d}.jpg"
        path.write_bytes(b"\xff\xd8\xff\xd9")
        frames.append({"time": t, "path": str(path), "width": 960, "height": 400, "luma": 0.3, "contrast": 0.2,
                       "sharpness": 100.0, "colourfulness": 0.1, "warmth": 0.0, "appeal": t / 100,
                       "palette": [{"rgb": "#102030", "share": 1.0}]})
    return {"frames": frames, "candidates": 6, "usable": 4, "rejected": {"black": 2}}


class StoreCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.store = SomniumStore(self.tmp / "somnium.db", self.tmp / "frames")
        self.addCleanup(self.store.close)


class Store(StoreCase):
    def test_sync_adds_notices_changes_moves_and_removals(self):
        changes = self.store.sync([ref(1, "/m/a.mkv"), ref(2, "/m/b.mkv")])
        self.assertEqual(changes, {"added": 2, "changed": 0, "moved": 0, "removed": 0})
        self.store.set_state(1, st.COMPLETED)
        changes = self.store.sync([ref(1, "/n/a.mkv"), ref(2, "/m/b.mkv", size=999)])
        self.assertEqual(changes, {"added": 0, "changed": 1, "moved": 1, "removed": 0})
        self.assertEqual(self.store.item(1).state, st.COMPLETED)  # a move keeps what was learned
        self.assertEqual(self.store.item(1).path, "/n/a.mkv")
        self.assertEqual(self.store.item(2).state, st.STALE)  # different bytes: probe again
        changes = self.store.sync([ref(1, "/n/a.mkv")])
        self.assertEqual(changes["removed"], 1)
        self.assertIsNone(self.store.item(2))

    def test_sync_is_idempotent_and_never_queues_quarantine(self):
        refs = [ref(1, "/m/a.mkv"), ref(2, "/dl/.chrysa-incoming/x/b.mkv")]
        self.store.sync(refs)
        self.assertEqual(self.store.sync(refs), {"added": 0, "changed": 0, "moved": 0, "removed": 0})
        self.assertEqual([i.media_id for i in self.store.items()], [1])

    def test_queue_order_resumes_interrupted_work_then_priority(self):
        self.store.sync([ref(1, "/a", priority=0), ref(2, "/b", priority=10), ref(3, "/c", priority=0)])
        self.assertEqual(self.store.next_item().media_id, 2)
        self.store.set_state(3, st.PAUSED)
        self.assertEqual(self.store.next_item().media_id, 3)  # what was interrupted continues first
        self.store.set_state(3, st.COMPLETED)
        self.store.set_state(2, st.FAILED, error_code="unsupported", error="x")
        self.assertEqual(self.store.next_item().media_id, 1)
        self.store.set_state(1, st.PARTIAL, retry_after=time.time() + 60)
        self.assertIsNone(self.store.next_item())  # backing off
        self.assertEqual(self.store.next_item(now=time.time() + 61).media_id, 1)

    def test_same_content_is_one_asset(self):
        self.store.sync([ref(1, "/m/a.mkv"), ref(2, "/copy/a.mkv")])
        first = self.store.record_probe(1, probe("s1-abc"), 1)
        second = self.store.record_probe(2, probe("s1-abc"), 1)
        self.assertEqual(first, second)
        self.store.record_frames(first, 1, frames_result(self.tmp / "frames" / "x"))
        self.assertEqual(len(self.store.frames_for(1)), 2)
        self.assertEqual(len(self.store.frames_for(2)), 2)

    def test_checkpoints_are_kept_per_stage_and_version(self):
        self.store.sync([ref(1, "/a")])
        asset = self.store.record_probe(1, probe("s1-1"), 1)
        self.store.save_checkpoint(asset, "frames", 1, {"next": 3})
        self.assertEqual(self.store.cursor(asset, "frames", 1), {"next": 3})
        self.assertIsNone(self.store.cursor(asset, "frames", 2))  # another algorithm version starts over
        self.store.record_frames(asset, 1, frames_result(self.tmp / "f"))
        self.assertIsNone(self.store.cursor(asset, "frames", 1))  # done: no stale checkpoint left behind
        self.assertEqual(self.store.stage_versions(asset), {"probe": ("done", 1), "frames": ("done", 1)})

    def test_frames_are_replaced_atomically(self):
        self.store.sync([ref(1, "/a")])
        asset = self.store.record_probe(1, probe("s1-1"), 1)
        self.store.record_frames(asset, 1, frames_result(self.tmp / "f", (1.0, 2.0, 3.0)))
        bad = frames_result(self.tmp / "f", (4.0,))
        bad["frames"].append({"time": 5.0})  # malformed: the whole write must roll back
        with self.assertRaises(KeyError):
            self.store.record_frames(asset, 1, bad)
        self.assertEqual([f.time for f in self.store.frames_for(1)], [1.0, 2.0, 3.0])

    def test_reanalysis_and_clearing_the_cache(self):
        self.store.sync([ref(1, "/a"), ref(2, "/b")])
        asset = self.store.record_probe(1, probe("s1-1"), 1)
        self.store.record_frames(asset, 1, frames_result(self.store.frames_dir / "aa" / "s1-1"))
        self.store.set_state(1, st.COMPLETED)
        self.assertEqual(self.store.request_reanalysis(1), 1)
        self.assertEqual(self.store.item(1).state, st.STALE)
        self.assertEqual(self.store.stage_versions(asset), {})
        self.store.clear_cache()
        self.assertFalse(self.store.frames_dir.exists())
        self.assertEqual(self.store.counts()["pending"], 2)
        self.assertIsNone(self.store.item(1).asset_id)

    def test_interrupted_items_are_held_for_resumption(self):
        self.store.sync([ref(1, "/a"), ref(2, "/b")])
        self.store.set_state(1, st.ANALYZING)
        self.store.set_state(2, st.SCHEDULED)
        self.store.hold_active(st.PARTIAL)
        self.assertEqual({i.state for i in self.store.items()}, {st.PARTIAL})

    def test_missing_files_return_to_the_queue(self):
        self.store.sync([ref(1, self.tmp / "later.mkv")])
        self.store.set_state(1, st.FAILED, error_code="missing_file")
        self.assertEqual(self.store.retry_missing(), 0)
        (self.tmp / "later.mkv").write_bytes(b"x")
        self.assertEqual(self.store.retry_missing(), 1)
        self.assertEqual(self.store.item(1).state, st.PENDING)

    def test_a_newer_schema_is_refused_and_migration_is_idempotent(self):
        self.store.close()
        SomniumStore(self.tmp / "somnium.db", self.tmp / "frames").close()  # opening twice is harmless
        con = sqlite3.connect(self.tmp / "somnium.db")
        con.execute(f"PRAGMA user_version = {st.SCHEMA_VERSION + 1}")
        con.close()
        with self.assertRaises(RuntimeError):
            SomniumStore(self.tmp / "somnium.db", self.tmp / "frames")

    def test_the_library_database_is_never_touched(self):
        self.assertFalse((self.tmp / "chrysa.db").exists())
        self.assertEqual(self.store.path.name, "somnium.db")


class Resources(unittest.TestCase):
    def snap(self, t, **values):
        defaults = dict(cpu_busy=0.05, mem_available=8 * GB, on_ac=True, battery=90.0, temperature=60.0,
                        idle_seconds=0.0, playing=False)
        defaults.update(values)
        return Snapshot(taken_at=t, **defaults)

    def test_latch_needs_persistence_both_ways(self):
        latch = Latch(trip=5, clear=10)
        self.assertFalse(latch.update(True, False, 0))
        self.assertFalse(latch.update(True, False, 4))
        self.assertTrue(latch.update(True, False, 5))
        self.assertTrue(latch.update(False, True, 6))
        self.assertTrue(latch.update(False, False, 12))  # neither bad nor clearly good: the clock restarts
        self.assertTrue(latch.update(False, True, 13))
        self.assertFalse(latch.update(False, True, 23))

    def test_playback_holds_at_once_and_resumes_after_a_grace_period(self):
        policy = Policy("automatic")
        self.assertTrue(policy.decide(self.snap(0)).run)
        decision = policy.decide(self.snap(1, playing=True))
        self.assertEqual((decision.run, decision.code), (False, "playback"))
        self.assertFalse(policy.decide(self.snap(2)).run)   # the player just closed: wait
        self.assertFalse(policy.decide(self.snap(15)).run)
        self.assertTrue(policy.decide(self.snap(23)).run)

    def test_a_brief_cpu_spike_does_not_stop_analysis(self):
        policy = Policy("automatic")
        self.assertTrue(policy.decide(self.snap(0, cpu_busy=0.9)).run)
        self.assertTrue(policy.decide(self.snap(5, cpu_busy=0.9)).run)
        self.assertEqual(policy.decide(self.snap(9, cpu_busy=0.9)).code, "busy")  # sustained
        self.assertFalse(policy.decide(self.snap(10, cpu_busy=0.4)).run)  # between thresholds: stays held
        self.assertFalse(policy.decide(self.snap(20, cpu_busy=0.1)).run)
        self.assertTrue(policy.decide(self.snap(51, cpu_busy=0.1)).run)

    def test_memory_heat_and_battery(self):
        policy = Policy("automatic")
        self.assertEqual(policy.decide(self.snap(0, mem_available=GB)).code, "memory")
        policy = Policy("automatic")
        self.assertTrue(policy.decide(self.snap(0, temperature=91)).run)
        self.assertEqual(policy.decide(self.snap(6, temperature=91)).code, "heat")
        self.assertFalse(policy.decide(self.snap(30, temperature=85)).run)  # not cool enough yet
        policy = Policy("automatic")
        self.assertEqual(policy.decide(self.snap(0, on_ac=False, idle_seconds=5)).code, "battery")
        self.assertTrue(policy.decide(self.snap(1, on_ac=False, idle_seconds=600)).run)  # away, battery 90 %
        policy = Policy("automatic")
        self.assertFalse(policy.decide(self.snap(0, on_ac=False, idle_seconds=600, battery=30)).run)

    def test_modes(self):
        self.assertEqual(Policy("paused").decide(self.snap(0)).code, "mode")
        idle = Policy("idle")
        self.assertEqual(idle.decide(self.snap(0, idle_seconds=10)).code, "away")
        self.assertTrue(Policy("idle").decide(self.snap(0, idle_seconds=400)).run)
        self.assertTrue(Policy("idle").decide(self.snap(0, idle_seconds=None, cpu_busy=0.05)).run)
        self.assertFalse(Policy("idle").decide(self.snap(0, idle_seconds=None, cpu_busy=0.5)).run)
        performance = Policy("performance")
        for t in range(0, 60, 5):
            decision = performance.decide(self.snap(t, cpu_busy=0.95))
        self.assertTrue(decision.run)
        self.assertGreater(decision.threads, 1)
        self.assertEqual(Policy("performance").decide(self.snap(0, playing=True)).code, "playback")
        automatic = Policy("automatic")
        self.assertEqual(automatic.decide(self.snap(0, idle_seconds=10)).threads, 1)
        self.assertEqual(automatic.decide(self.snap(1, idle_seconds=600)).threads, 2)  # away: a little faster

    def test_unknown_readings_are_not_alarming(self):
        decision = Policy("automatic").decide(Snapshot(taken_at=0))
        self.assertTrue(decision.run)

    def test_sysfs_power_and_temperature(self):
        import tempfile

        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        for name, kind, extra in (("ACAD", "Mains", {"online": "0"}), ("BAT0", "Battery", {"capacity": "42"})):
            (root / name).mkdir()
            (root / name / "type").write_text(kind + "\n")
            for key, value in extra.items():
                (root / name / key).write_text(value + "\n")
        self.assertEqual(_power(str(root)), (False, 42.0))  # no battery status: the adapter decides
        (root / "BAT0" / "status").write_text("Discharging\n")
        (root / "ACAD" / "online").write_text("1\n")  # the battery's status wins, without reading this
        self.assertEqual(_power(str(root)), (False, 42.0))
        (root / "BAT0" / "status").write_text("Charging\n")
        self.assertEqual(_power(str(root)), (True, 42.0))
        self.assertEqual(_power(str(root / "nothing")), (None, None))
        hwmon = root / "hwmon"
        for entry, name in (("hwmon0", "acpitz"), ("hwmon1", "k10temp")):
            (hwmon / entry).mkdir(parents=True)
            (hwmon / entry / "name").write_text(name + "\n")
            (hwmon / entry / "temp1_input").write_text("63250\n")
        self.assertEqual(_find_cpu_temperature(str(hwmon)), str(hwmon / "hwmon1" / "temp1_input"))


class Protocol(unittest.TestCase):
    def test_round_trip_and_version_check(self):
        line = encode({"type": "job", "id": "1", "path": "/m/café \udcff.mkv"})
        self.assertTrue(line.endswith("\n"))
        message = decode(line)
        self.assertEqual(message["v"], PROTOCOL)
        self.assertEqual(message["path"], "/m/café \udcff.mkv")  # a non-UTF-8 byte survives as Python sees it
        self.assertIsNone(decode('{"v": 99, "type": "job"}'))
        self.assertIsNone(decode("not json"))
        self.assertIsNone(decode('{"v": 1}'))


def python_fingerprint(path: Path) -> str:
    """Fingerprint v1, written from its description in probe.hpp."""
    size = path.stat().st_size
    digest = hashlib.sha256(b"somnium-fp-1\0" + size.to_bytes(8, "little"))
    sample, count = 64 * 1024, 16
    with open(path, "rb") as handle:
        if size <= sample * count:
            digest.update(handle.read())
        else:
            for k in range(count):
                handle.seek((size - sample) * k // (count - 1))
                digest.update(handle.read(sample))
    return "s1-" + digest.hexdigest()[:32]


@unittest.skipUnless(sys.platform == "linux", "the worker is built for Linux")
class Fingerprint(TempDirCase):
    def test_the_worker_and_its_description_agree(self):
        """Python recomputes the worker's fingerprint; small and sparse multi-GB files take both code paths."""
        from chrysa.somnium.native import worker_path
        from chrysa.somnium.worker import WorkerProcess

        binary = worker_path()
        if binary is None:
            self.skipTest("somnium-worker is not built")
        small = self.tmp / "small.bin"
        small.write_bytes(os.urandom(300_000))
        large = self.tmp / "large.bin"
        with open(large, "wb") as handle:  # sparse 3 GB, with real bytes at a few of the sampled offsets
            handle.truncate(3 * 1024 ** 3)
            for offset in (0, 1024 ** 3, 3 * 1024 ** 3 - 70_000):
                handle.seek(offset)
                handle.write(os.urandom(70_000))
        worker = WorkerProcess([str(binary)])
        worker.start()
        self.addCleanup(worker.stop)
        # The worker reports the fingerprint as part of a successful probe, so compare on a real video.
        video = self.tmp / "v.mkv"
        if not _make_clip(video, "testsrc2", 4):
            self.skipTest("ffmpeg with libx264 is not available")
        worker.send({"type": "job", "id": "fp", "path": str(video), "stages": ["probe"]})
        result = _wait_for(worker, "stage_done")
        self.assertEqual(result["result"]["fingerprint"], python_fingerprint(video))
        self.assertNotEqual(python_fingerprint(small), python_fingerprint(large))
        for path in (small, large):  # the same digest from the worker for a whole file and a sampled one
            self.assertEqual(_worker_fingerprint(binary, path), python_fingerprint(path))


def _worker_fingerprint(binary: Path, path: Path) -> str:
    """The worker's fingerprint of any file (``somnium-worker --fingerprint FILE``), video or not."""
    import subprocess

    out = subprocess.run([str(binary), "--fingerprint", str(path)], capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


def _make_clip(path: Path, source: str, seconds: int, extra: str = "") -> bool:
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        return False
    command = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"{source}=size=640x272:rate=24:duration={seconds}"]
    if extra:
        command += ["-vf", extra]
    command += ["-c:v", "libx264", "-g", "24", "-pix_fmt", "yuv420p", str(path)]
    return subprocess.run(command, capture_output=True).returncode == 0


def _wait_for(worker, kind: str, timeout: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = worker.messages.get(timeout=max(0.01, deadline - time.monotonic()))
        if message["type"] == kind:
            return message
        if message["type"] in ("job_failed", "exit"):
            raise AssertionError(f"worker: {message}")
    raise AssertionError(f"no {kind} message")


class _AlwaysRun:
    def snapshot(self, playing, own=None):
        return Snapshot(time.time(), cpu_busy=0.0, mem_available=8 * GB, on_ac=True, idle_seconds=0.0, playing=playing)


class EngineCase(StoreCase):
    def make_media(self, count=2):
        refs = []
        for n in range(1, count + 1):
            path = self.tmp / f"film{n}.mkv"
            path.write_bytes(bytes([n]) * 4096)
            refs.append(ref(n, path, size=4096, mtime=path.stat().st_mtime))
        return refs

    def engine(self, behaviour="normal", log=None):
        command = [sys.executable, str(FAKE), behaviour, str(log or self.tmp / "worker.log")]
        self.events = []
        engine = Engine(self.store, lambda: command, lambda kind, payload: self.events.append((kind, payload)),
                        probe=_AlwaysRun())
        self.addCleanup(engine.stop)
        return engine

    def wait(self, condition, timeout=20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timed out; queue: {[(i.media_id, i.state, i.error_code) for i in self.store.items()]}")

    def state(self, media_id):
        """The item's state, or None before the engine thread has taken the sync in."""
        item = self.store.item(media_id)
        return item.state if item else None

    def received(self):
        path = self.tmp / "worker.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class Coordinator(EngineCase):
    def test_analyses_the_queue_and_reports(self):
        engine = self.engine()
        engine.start()
        engine.sync(self.make_media(2))
        self.wait(lambda: self.store.counts()["completed"] == 2)
        self.assertEqual(len(self.store.frames_for(1)), 3)
        self.assertIn(("frames", 1), self.events)
        self.wait(lambda: engine.status().state == "idle")

    def test_a_crashing_file_is_set_aside_and_the_rest_continue(self):
        with mock.patch.object(engine_module, "MAX_ATTEMPTS", 2):
            engine = self.engine("crash")
            engine.start()
            engine.sync(self.make_media(1))
            self.wait(lambda: self.state(1) == st.FAILED, timeout=30)
        item = self.store.item(1)
        self.assertEqual(item.error_code, "worker_crash")
        self.assertGreaterEqual(item.attempts, 2)

    def test_a_crash_resumes_from_the_last_checkpoint(self):
        engine = self.engine("crash_once")
        engine.start()
        engine.sync(self.make_media(1))
        self.wait(lambda: self.state(1) == st.COMPLETED, timeout=30)
        jobs = [m for m in self.received() if m.get("type") == "job" and "frames" in m["stages"]]
        self.assertGreaterEqual(len(jobs), 2)
        self.assertEqual(jobs[-1]["resume"]["frames"]["next"], 3)  # not from the start

    def test_a_hung_worker_is_replaced(self):
        with mock.patch.object(engine_module, "SILENCE_LIMIT", 1.5), mock.patch.object(engine_module, "MAX_ATTEMPTS", 1):
            engine = self.engine("hang")
            engine.start()
            engine.sync(self.make_media(1))
            self.wait(lambda: self.state(1) == st.FAILED, timeout=30)

    def test_a_permanent_failure_is_recorded(self):
        engine = self.engine("fail")
        engine.start()
        engine.sync(self.make_media(1))
        self.wait(lambda: self.state(1) == st.FAILED)
        self.assertEqual(self.store.item(1).error_code, "decode_failed")

    def test_playback_pauses_and_turning_off_stops_the_worker(self):
        engine = self.engine()
        engine.start()
        engine.set_playing(True)
        engine.sync(self.make_media(1))
        self.wait(lambda: engine.status().state == "holding")
        self.assertEqual(engine.status().reason, "Paused while you watch")
        self.assertEqual(self.store.counts()["completed"], 0)
        engine.set_enabled(False)
        self.wait(lambda: engine.status().state == "off")
        self.assertIsNone(engine._worker)

    def test_duplicates_are_analysed_once(self):
        refs = self.make_media(1)
        twin = self.tmp / "twin.mkv"
        twin.write_bytes((self.tmp / "film1.mkv").read_bytes())
        refs.append(ref(2, twin, size=4096, mtime=twin.stat().st_mtime))
        engine = self.engine()
        engine.start()
        engine.sync(refs)
        self.wait(lambda: self.store.counts()["completed"] == 2)
        frame_jobs = [m for m in self.received() if m.get("type") == "job" and "frames" in m["stages"]]
        self.assertEqual(len(frame_jobs), 1)

    def test_missing_worker_is_reported_not_fatal(self):
        engine = Engine(self.store, lambda: None, probe=_AlwaysRun())
        self.addCleanup(engine.stop)
        engine.start()
        engine.sync(self.make_media(1))
        deadline = time.monotonic() + 5
        while engine.status().state != "unavailable" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(engine.status().state, "unavailable")
        self.assertEqual(self.store.item(1).state, st.PENDING)

    def test_media_files_are_only_read(self):
        refs = self.make_media(2)
        before = {r.path: (hashlib.sha256(Path(r.path).read_bytes()).hexdigest(), os.stat(r.path).st_mtime_ns) for r in refs}
        engine = self.engine()
        engine.start()
        engine.sync(refs)
        self.wait(lambda: self.store.counts()["completed"] == 2)
        after = {r.path: (hashlib.sha256(Path(r.path).read_bytes()).hexdigest(), os.stat(r.path).st_mtime_ns) for r in refs}
        self.assertEqual(before, after)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.suffix == ".mkv"), ["film1.mkv", "film2.mkv"])


if __name__ == "__main__":
    unittest.main()
