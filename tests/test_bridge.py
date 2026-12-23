"""The local bridge (contract v1) and Somnium's place in the shared GPU/inference broker."""

import os
import subprocess
import sys
import tempfile
import unittest

from chrysa.bridge import Bridge
from chrysa.somnium import gpubroker
from chrysa.somnium.resources import Policy, Snapshot, _outranked

from tests.helpers import LibraryCase, make_tree

GB = 1024 ** 3


class BridgeContract(LibraryCase):
    def setUp(self):
        super().setUp()
        make_tree(self.media, {"Blade Runner 2049 (2017).mkv": 10, "Heat (1995).mkv": 10})
        self.durations = {"Blade Runner 2049 (2017).mkv": 9800.0, "Heat (1995).mkv": 10200.0}
        self.scan()
        self.bridge = Bridge(self.library)

    def test_version_and_unknown_operations_are_refused(self):
        self.assertEqual(self.bridge.handle({"v": 9, "op": "status"})["error"], "unsupported_version")
        self.assertEqual(self.bridge.handle({"v": 1, "op": "drop_tables"})["error"], "unknown_op")
        self.assertEqual(self.bridge.handle("status")["error"], "unsupported_version")

    def test_search_finds_titles_by_name(self):
        reply = self.bridge.handle({"v": 1, "op": "library.search", "query": "blade runner"})
        self.assertTrue(reply["ok"])
        self.assertEqual([t["title"] for t in reply["titles"]], ["Blade Runner 2049"])

    def test_arguments_are_validated(self):
        self.assertFalse(self.bridge.handle({"v": 1, "op": "library.search", "query": ""})["ok"])
        self.assertFalse(self.bridge.handle({"v": 1, "op": "library.search", "query": "x" * 500})["ok"])
        self.assertFalse(self.bridge.handle({"v": 1, "op": "similar"})["ok"])

    def test_window_operations_need_the_running_app(self):
        for op in ("play", "control", "downloads"):
            self.assertEqual(self.bridge.handle({"v": 1, "op": op, "media_id": 1})["error"], "window_required")

    def test_status_reports_counts_without_a_window(self):
        reply = self.bridge.handle({"v": 1, "op": "status"})
        self.assertFalse(reply["running"])
        self.assertEqual(reply["counts"].get("movie"), 2)


HOLD = ("import sys, time; sys.path.insert(0, sys.argv[1]); from chrysa.somnium import gpubroker; "
        "l = gpubroker.Lease('jarvis', 2, ttl=30); l.renew(sys.argv[2]); print('ready', flush=True); time.sleep(30)")


class Broker(unittest.TestCase):
    def setUp(self):
        self.run_dir = tempfile.mkdtemp(prefix="chrysa-xdg-")
        os.chmod(self.run_dir, 0o700)
        self.old = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.run_dir
        self.addCleanup(self._restore)

    def _restore(self):
        if self.old is None:
            os.environ.pop("XDG_RUNTIME_DIR", None)
        else:
            os.environ["XDG_RUNTIME_DIR"] = self.old

    def holder(self, state):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        proc = subprocess.Popen([sys.executable, "-c", HOLD, root, state], stdout=subprocess.PIPE, text=True,
                                env=os.environ.copy())
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        return proc

    def test_a_resident_jarvis_does_not_pause_analysis(self):
        self.holder("resident")
        self.assertIsNone(_outranked())

    def test_a_generating_jarvis_pauses_analysis(self):
        self.holder("busy")
        self.assertEqual(_outranked(), "JARVIS")
        snap = Snapshot(taken_at=0, cpu_busy=0.05, mem_available=8 * GB, on_ac=True, battery=90.0,
                        temperature=60.0, idle_seconds=600.0, outranked=_outranked())
        decision = Policy("automatic").decide(snap)
        self.assertEqual((decision.run, decision.code), (False, "priority"))

    def test_no_broker_activity_changes_nothing(self):
        self.assertIsNone(_outranked())
        self.assertEqual(gpubroker.leases(), [])


if __name__ == "__main__":
    unittest.main()
