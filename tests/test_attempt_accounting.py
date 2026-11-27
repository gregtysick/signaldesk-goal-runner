"""Synthetic controller accounting; no provider calls or production data."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_pilot import manifest
from build_vault_goal_runner.pilot import Loop, StateError, initialize, read_json


class AttemptAccountingTests(unittest.TestCase):
    def test_interrupted_runtime_checkpoint_is_preserved_and_holds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pilot"
            initialize(root, manifest(), "synthetic fixture", time.time() + 600)
            interrupted = root / ("runtime.json." + "a" * 32 + ".tmp")
            interrupted.write_bytes(b'{"status":"running"}')
            with self.assertRaisesRegex(StateError, "interrupted runtime checkpoint"):
                Loop(root)
            self.assertEqual(interrupted.read_bytes(), b'{"status":"running"}')

    def test_legacy_root_never_acquires_trusted_attempt_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pilot"
            initialize(root, manifest(), "synthetic fixture", time.time() + 600)
            loop = Loop(root)
            for record in loop.runtime["tasks"].values():
                record.pop("attempts_version")
            loop.checkpoint()
            self.assertEqual(Loop(root).tick(), "running")
            record = read_json(root / "runtime.json")["tasks"]["task-1"]
            self.assertNotIn("attempts_version", record)
            self.assertEqual(record["attempts"], 0)

    def test_interrupted_launch_preserves_intent_and_attempt_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pilot"
            initialize(root, manifest(), "synthetic fixture", time.time() + 600)
            with patch("build_vault_goal_runner.pilot.subprocess.Popen", side_effect=OSError("launch interrupted")):
                with self.assertRaises(OSError):
                    Loop(root).tick()
            record = read_json(root / "runtime.json")["tasks"]["task-1"]
            self.assertEqual(record["attempts"], 1)
            self.assertEqual(record["phase"], "running-worker")
            self.assertTrue(record["active_run"])
            self.assertEqual(Loop(root).tick(), "waiting")
            self.assertEqual(read_json(root / "runtime.json")["tasks"]["task-1"]["attempts"], 1)

    def test_worker_attempts_survive_review_repair_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pilot"
            data = manifest()
            data["profiles"][0]["fixture_behavior"] = "bad-first"
            initialize(root, data, "synthetic fixture", time.time() + 600)
            self.assertEqual(Loop(root).tick(), "running")
            state = read_json(root / "runtime.json")["tasks"]["task-1"]
            self.assertEqual((state["attempts"], state["repairs"]), (1, 1))
            self.assertEqual(Loop(root).tick(), "running")
            state = read_json(root / "runtime.json")["tasks"]["task-1"]
            self.assertEqual((state["attempts"], state["repairs"]), (2, 1))
            self.assertEqual(Loop(root).accepted()["sequence"], 1)


if __name__ == "__main__":
    unittest.main()
