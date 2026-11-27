import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from test_pilot import manifest
from build_vault_goal_runner.pilot import Loop, StateError, initialize, read_json, save
from build_vault_goal_runner.adaptive_runtime import begin, finish, _usage


class AdaptiveRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "pilot"
        env = patch.dict(os.environ, {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
        env.start()
        self.addCleanup(env.stop)

    def setup_loop(self, enabled=True, bad=False):
        m = manifest()
        m["tasks"] = m["tasks"][:1]
        if enabled:
            m["attempt_telemetry"] = True
            for p in m["profiles"]:
                p["telemetry"] = {"actor": p["id"], "account": "fixture-account", "runtime": "fixture-runtime"}
        if bad:
            m["profiles"][0]["fixture_behavior"] = "bad-first"
        initialize(self.root, m, "fixture approval", time.time() + 600)
        return Loop(self.root)

    def rows(self):
        return read_json(self.root / "adaptive-attempts.json")

    def run_complete(self):
        for _ in range(10):
            if Loop(self.root).tick() == "complete":
                return
        self.fail("fixture did not complete")

    def test_opt_in_loop_records_raw_worker_and_reviewer(self):
        self.setup_loop()
        self.run_complete()
        loop = Loop(self.root)
        rows = sorted(self.rows().values(), key=lambda r: r["attempt_number"])
        self.assertEqual([r["attempt_number"] for r in rows], [1, 2])
        self.assertEqual([r["verdict"] for r in rows], ["unknown", "unknown"])
        self.assertTrue(all(r["independent_verified"] is None and r["input_tokens"] is None for r in rows))
        self.assertEqual(loop.accepted()["sequence"], 1)
        self.assertEqual(loop.runtime["tasks"]["task-1"]["phase"], "accepted")

    def test_restart_and_finish_replay_are_idempotent(self):
        loop = self.setup_loop()
        task = loop.manifest["tasks"][0]
        record = loop.runtime["tasks"][task["id"]]
        response = loop.invoke(task, record, "worker")
        self.assertIsNotNone(response)
        loop.checkpoint()
        restarted = Loop(self.root)
        record = restarted.runtime["tasks"][task["id"]]
        run = record["active_run"]
        directory = self.root / "runs" / run
        before = self.rows()
        self.assertFalse(finish(restarted, task, record, "worker", 0, read_json(directory / "request.json"), read_json(directory / "done.json")))
        self.assertEqual(self.rows(), before)
        self.assertEqual(record["telemetry_count"], 1)
        begin(restarted, task, record, "worker", run, read_json(directory / "request.json")["profile"])
        self.assertEqual(record["telemetry_count"], 1)

    def test_default_has_no_ledger(self):
        self.setup_loop(False)
        self.run_complete()
        self.assertFalse((self.root / "adaptive-attempts.json").exists())
        self.assertEqual(Loop(self.root).accepted()["sequence"], 1)

    def test_usage_valid_missing_invalid_and_unknown_model(self):
        path = Path(self.temp.name) / "codex.jsonl"
        path.write_text(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 12, "cached_input_tokens": 3, "output_tokens": 4, "reasoning_output_tokens": 2}}))
        self.assertEqual(_usage(path), {"input_tokens": 12, "cached_tokens": 3, "output_tokens": 4, "reasoning_tokens": 2})
        path.write_text(json.dumps({"type": "turn.completed", "usage": {}}))
        self.assertTrue(all(v is None for v in _usage(path).values()))
        path.write_text(json.dumps({"type": "item.completed"}))
        self.assertTrue(all(v is None for v in _usage(path).values()))
        for value in (-1, True):
            path.write_text(json.dumps({"type": "turn.completed", "usage": {"input_tokens": value}}))
            with self.assertRaises(StateError): _usage(path)
        for text in ("{", '\n'.join([json.dumps({"type": "turn.completed", "usage": {}})] * 2)):
            path.write_text(text)
            with self.assertRaises(StateError): _usage(path)
        self.setup_loop(); self.run_complete()
        self.assertTrue(all(r["observed_model"] == "unknown" for r in self.rows().values()))

    def test_corrupt_request_result_and_pin_hold(self):
        loop = self.setup_loop()
        task = loop.manifest["tasks"][0]
        record = loop.runtime["tasks"][task["id"]]
        loop.invoke(task, record, "worker")
        directory = self.root / "runs" / record["active_run"]
        request = read_json(directory / "request.json")
        done = read_json(directory / "done.json")
        changed = dict(request, feedback="changed")
        with self.assertRaises(StateError): finish(loop, task, record, "worker", 0, changed, done)
        result_path = directory / "result.json"
        original = result_path.read_bytes()
        result_path.write_bytes(b'{}')
        with self.assertRaises(StateError): finish(loop, task, record, "worker", 0, request, done)
        result_path.write_bytes(original)
        loop.pin = "changed"
        with self.assertRaises(StateError): finish(loop, task, record, "worker", 0, request, done)

    def test_shared_repairs_are_unchanged_by_telemetry(self):
        self.setup_loop(bad=True)
        self.run_complete()
        loop = Loop(self.root)
        self.assertEqual(loop.runtime["tasks"]["task-1"]["repairs"], 1)
        rows = sorted(self.rows().values(), key=lambda r: r["attempt_number"])
        self.assertEqual([r["repair_count"] for r in rows], [0, 0, 1, 1])
        self.assertEqual(loop.accepted()["sequence"], 1)

    def test_empty_or_missing_active_run_holds(self):
        loop = self.setup_loop()
        task = loop.manifest["tasks"][0]
        record = loop.runtime["tasks"][task["id"]]
        for run in (None, ""):
            record["active_run"] = run
            with self.assertRaises(StateError): finish(loop, task, record, "worker", 0, {}, {})
        self.assertFalse((self.root / "adaptive-attempts.json").exists())

    def test_opt_in_must_be_boolean(self):
        m = manifest()
        m["attempt_telemetry"] = 1
        with self.assertRaises(StateError): initialize(self.root, m, "approval", time.time() + 600)


if __name__ == "__main__":
    unittest.main()
