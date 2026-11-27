import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner.pilot import Loop, initialize, read_json, save, StateError, safe_path


def manifest():
    return {"version": 2, "scope": "disposable-nonproduction", "incremental_spend_ceiling": 0,
            "goal": "Build a three-part disposable demonstration", "max_repairs": 2,
            "timeout_seconds": 10, "max_invocations": 20,
            "profiles": [{"id": "worker-a", "adapter": "synthetic", "role": "worker", "skills": ["code"], "cost_rank": 1, "qualified": True},
                         {"id": "worker-b", "adapter": "synthetic", "role": "worker", "skills": ["code"], "cost_rank": 2, "qualified": True},
                         {"id": "reviewer", "adapter": "synthetic", "role": "reviewer", "skills": ["code"], "cost_rank": 1, "qualified": True}],
            "tasks": [{"id": f"task-{i}", "depends": [] if i == 1 else [f"task-{i-1}"],
                       "instruction": f"Produce artifact {i}", "skills": ["code"],
                       "outputs": [f"task-{i}.txt"], "fixture_files": {f"task-{i}.txt": f"artifact {i}\n"}} for i in range(1, 4)]}


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bvgr-pilot-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "pilot"
        self.env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        self.patchenv = patch.dict(os.environ, {"PYTHONPATH": self.env["PYTHONPATH"]})
        self.patchenv.start()
        self.addCleanup(self.patchenv.stop)

    def init(self, value=None):
        initialize(self.root, value or manifest(), "owner-approved disposable fixture", time.time() + 600)
        return Loop(self.root)

    def run_all(self):
        result = subprocess.run([sys.executable, "-B", "-m", "build_vault_goal_runner.pilot", "run", "--root", str(self.root)],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_three_tasks_reviewed_and_replay_has_no_calls_or_duplicate_effects(self):
        self.init()
        self.run_all()
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file() and p.name != "runtime.json"}
        self.run_all()
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file() and p.name != "runtime.json"}
        self.assertEqual(before, after)
        self.assertEqual(Loop(self.root).runtime["calls"], 6)
        self.assertEqual(Loop(self.root).accepted()["sequence"], 3)

    def test_review_failure_automatically_repairs_and_feedback_is_durable(self):
        m = manifest(); m["profiles"][0]["fixture_behavior"] = "bad-first"
        self.init(m); self.run_all()
        records = Loop(self.root).runtime["tasks"]
        self.assertTrue(all(v["repairs"] == 1 for v in records.values()))

    def test_worker_outage_switches_profile_without_owner_prompt(self):
        m = manifest(); m["profiles"][0]["fixture_behavior"] = "unavailable"
        loop = self.init(m)
        self.assertEqual(loop.tick(), "running")
        self.run_all()
        task = Loop(self.root).runtime["tasks"]["task-1"]
        request = read_json(self.root / "runs" / task["worker_run"] / "request.json")
        self.assertEqual(request["profile"]["id"], "worker-b")

    def test_all_workers_unavailable_wait_without_model_polling_then_resume(self):
        loop = self.init(); loop.runtime["cooldowns"] = {"worker-a": time.time()+300, "worker-b": time.time()+300}; loop.checkpoint()
        self.assertEqual(Loop(self.root).tick(), "waiting")
        self.assertEqual(Loop(self.root).runtime["calls"], 0)
        state = read_json(self.root / "runtime.json"); state["cooldowns"] = {}; save(self.root / "runtime.json", state)
        self.run_all()

    def test_changed_manifest_at_sequence_zero_is_rejected(self):
        self.init(); m = read_json(self.root / "manifest.json"); m["goal"] = "substituted"; save(self.root / "manifest.json", m)
        with self.assertRaises(StateError): Loop(self.root)

    def test_exact_crlf_and_unicode_are_preserved_through_review(self):
        m = manifest(); m["tasks"][0]["fixture_files"]["task-1.txt"] = "caf\u00e9\r\n"
        self.init(m); self.run_all()
        self.assertEqual((self.root / "workspace" / "task-1.txt").read_bytes(), "caf\u00e9\r\n".encode())

    def test_repair_limit_is_not_reset_by_restart(self):
        m = manifest(); m["max_repairs"] = 0; m["profiles"][0]["fixture_behavior"] = "bad-first"
        self.init(m)
        self.assertEqual(Loop(self.root).tick(), "blocked")
        calls = Loop(self.root).runtime["calls"]
        self.assertEqual(Loop(self.root).tick(), "blocked")
        self.assertEqual(Loop(self.root).runtime["calls"], calls)

    def test_interrupted_partial_apply_reconciles_without_second_worker_call(self):
        m = manifest(); m["tasks"][0]["outputs"].append("second.txt"); m["tasks"][0]["fixture_files"]["second.txt"] = "second\n"
        loop = self.init(m)
        from build_vault_goal_runner.pilot import _atomic_replace
        def interrupt(path, data, **kwargs):
            if path.name == "second.txt": raise OSError("injected interruption")
            return _atomic_replace(path, data, **kwargs)
        with patch("build_vault_goal_runner.pilot._atomic_replace", side_effect=interrupt):
            with self.assertRaises(OSError): loop.tick()
        self.assertEqual(Loop(self.root).runtime["tasks"]["task-1"]["phase"], "applying")
        self.run_all()
        self.assertEqual(Loop(self.root).runtime["calls"], 6)

    def test_revocation_and_expiry_prevent_progress(self):
        self.init(); (self.root / "PAUSE").touch()
        with self.assertRaises(StateError): Loop(self.root)
        (self.root / "PAUSE").unlink(); binding = read_json(self.root / "binding.json"); binding["expires_at"] = 0; save(self.root / "binding.json", binding)
        with self.assertRaises(StateError): Loop(self.root)

    def test_accepted_artifact_drift_prevents_dependency_execution(self):
        loop = self.init(); loop.tick(); (self.root / "workspace" / "task-1.txt").write_text("changed")
        with self.assertRaises(StateError): Loop(self.root).tick()
        self.assertFalse((self.root / "workspace" / "task-2.txt").exists())

    def test_unowned_existing_artifact_is_not_overwritten(self):
        self.init(); path = self.root / "workspace" / "task-1.txt"; path.write_text("unowned")
        # Initial inputs outside the controller's ownership must not be adopted.
        with self.assertRaises(StateError): Loop(self.root).tick()
        self.assertEqual(path.read_text(), "unowned")

    def test_model_dispatch_has_no_implicit_grant(self):
        m = manifest(); m["profiles"][0].update(adapter="codex", model="qualified-model", reasoning="high")
        loop = self.init(m)
        with self.assertRaisesRegex(StateError, "dispatch grant missing"): loop.tick()
        self.assertEqual(Loop(self.root).runtime["calls"], 0)

    def test_blocked_status_is_latched_across_restart(self):
        loop = self.init(); loop.checkpoint("blocked", "provider usage unknown")
        self.assertEqual(Loop(self.root).tick(), "blocked")
        self.assertEqual(Loop(self.root).runtime["calls"], 0)

    def test_rejected_artifact_changed_before_repair_is_preserved(self):
        m = manifest(); m["profiles"][0]["fixture_behavior"] = "bad-first"
        loop = self.init(m); loop.tick()
        path = self.root / "workspace" / "task-1.txt"; path.write_text("external edit")
        with self.assertRaisesRegex(StateError, "changed before repair"): Loop(self.root).tick()
        self.assertEqual(path.read_text(), "external edit")

    def test_duplicate_controllers_are_excluded(self):
        from build_vault_goal_runner.state import _local_lock
        self.init()
        with _local_lock(self.root / "controller.lock"):
            result = subprocess.run([sys.executable, "-m", "build_vault_goal_runner.pilot", "run", "--root", str(self.root)], env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(Loop(self.root).runtime["calls"], 0)

    def test_scheduler_bootstrap_works_without_inherited_pythonpath(self):
        self.init(); env = dict(os.environ); env.pop("PYTHONPATH", None)
        src = str(Path(__file__).resolve().parents[1] / "src")
        code = f"import sys;sys.path.insert(0,{src!r});from build_vault_goal_runner.pilot import main;sys.exit(main(['run','--root',{str(self.root)!r}]))"
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_real_controller_kill_recovers_finished_proposal_without_repeating_call(self):
        m = manifest(); m["profiles"][0]["fixture_behavior"] = "slow"; self.init(m)
        process = subprocess.Popen([sys.executable, "-B", "-m", "build_vault_goal_runner.pilot", "run", "--root", str(self.root)], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            end = time.time() + 10
            record = None
            while time.time() < end:
                record = read_json(self.root / "runtime.json")["tasks"]["task-1"]
                if record["phase"] == "running-worker" and (self.root / "runs" / record["active_run"] / "process.json").exists(): break
                time.sleep(.03)
            self.assertEqual(record["phase"], "running-worker")
            process.kill(); process.wait(timeout=5)
            done = self.root / "runs" / record["active_run"] / "done.json"
            end = time.time() + 10
            while not done.exists() and time.time() < end: time.sleep(.05)
            self.assertTrue(done.exists())
            self.run_all()
            self.assertEqual(Loop(self.root).runtime["calls"], 6)
        finally:
            if process.poll() is None: process.kill(); process.wait()

    def test_links_rejected(self):
        target = Path(self.temp.name) / "real"; target.mkdir()
        link = Path(self.temp.name) / "link"
        try: link.symlink_to(target, target_is_directory=True)
        except OSError: self.skipTest("symlink privilege unavailable")
        with self.assertRaises(StateError): safe_path(link / "new")


if __name__ == "__main__": unittest.main()
