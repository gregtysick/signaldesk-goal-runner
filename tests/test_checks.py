import json
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from build_vault_goal_runner.pilot import Loop, initialize, read_json, save, StateError
from test_pilot import manifest
from build_vault_goal_runner import checks
from build_vault_goal_runner.pilot import digest


class CheckGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "goal"

    def init(self, content):
        m = manifest()
        first = m["tasks"][0]
        first["outputs"] = ["module.py"]
        first["fixture_files"] = {"module.py": content}
        first["checks"] = ["python-syntax"]
        m["max_repairs"] = 0
        initialize(self.root, m, "approved synthetic check-gate test", time.time()+600)
        return Loop(self.root)

    def test_reviewer_acceptance_cannot_bypass_failing_syntax(self):
        loop = self.init("def invalid(\n")
        self.assertEqual(loop.tick(), "blocked")
        self.assertEqual(Loop(self.root).store.read()["sequence"], 0)
        self.assertFalse((self.root / "workspace" / "task-2.txt").exists())
        self.assertEqual(Loop(self.root).runtime["calls"], 2)

    def test_successful_check_receipt_is_required_and_pinned(self):
        loop = self.init("x = 1\n")
        self.assertEqual(loop.tick(), "running")
        state = Loop(self.root).accepted()
        reference = state["events"]["task-1"]["checks"]
        receipt = self.root / reference["path"]
        value = read_json(receipt); value["passed"] = False; save(receipt, value)
        with self.assertRaisesRegex(StateError, "test acceptance receipt changed"): Loop(self.root).accepted()

    def test_resume_after_review_does_not_repeat_model_invocation(self):
        loop = self.init("x = 1\n")
        with patch("build_vault_goal_runner.checks.execute", side_effect=OSError("interruption before check")):
            with self.assertRaises(OSError): loop.tick()
        self.assertEqual(Loop(self.root).runtime["tasks"]["task-1"]["phase"], "checking")
        self.assertEqual(Loop(self.root).runtime["calls"], 2)
        self.assertEqual(Loop(self.root).tick(), "running")
        self.assertEqual(Loop(self.root).runtime["calls"], 2)
        self.assertEqual(Loop(self.root).accepted()["sequence"], 1)

    def test_unknown_check_is_rejected_before_any_directory_is_created(self):
        m = manifest(); m["tasks"][0]["checks"] = ["arbitrary-shell"]
        with self.assertRaises(StateError): initialize(self.root, m, "synthetic", time.time()+600)
        self.assertFalse(self.root.exists())

    def test_unittest_requires_pinned_runtime(self):
        m = manifest(); m["tasks"][0]["checks"] = ["python-unittest"]
        with self.assertRaisesRegex(StateError, "pinned check runtime"): initialize(self.root, m, "synthetic", time.time()+600)

    def native_result(self, summary):
        loop = self.init("x = 1\n")
        directory = self.root / "runs" / "review-fixture"; directory.mkdir()
        executable = Path(self.temp.name) / "native.exe"; executable.write_bytes(b"test-only-not-executed")
        def native(command, **kwargs):
            self.assertEqual(command[1:4], ["sandbox", "-P", ":read-only"])
            kwargs["stdout_path"].write_text("BVGR_TEST_RESULT=" + json.dumps(summary) + "\n")
            kwargs["stderr_path"].write_bytes(b"")
            return 0
        runtime = {"executable": str(executable), "executable_sha256": digest(executable.read_bytes())}
        with patch.object(checks, "os", SimpleNamespace(name="nt", environ=os.environ)), patch("build_vault_goal_runner.windows_job.run", side_effect=native):
            return checks.execute(self.root, {"checks": ["python-unittest"], "minimum_tests": 1}, {}, "review-fixture", runtime)

    def test_zero_tests_cannot_pass_even_with_successful_process_exit(self):
        result = self.native_result(dict(tests=0, run=0, failures=0, errors=0, skipped=0, expected_failures=0, unexpected_successes=0))
        self.assertFalse(result["passed"])

    def test_expected_failure_cannot_be_presented_as_all_tests_passing(self):
        result = self.native_result(dict(tests=1, run=1, failures=0, errors=0, skipped=0, expected_failures=1, unexpected_successes=0))
        self.assertFalse(result["passed"])

    def test_real_pass_summary_is_bound_to_receipt(self):
        result = self.native_result(dict(tests=1, run=1, failures=0, errors=0, skipped=0, expected_failures=0, unexpected_successes=0))
        self.assertTrue(result["passed"])
        self.assertEqual(result["sha256"], digest((self.root / result["path"]).read_bytes()))


if __name__ == "__main__": unittest.main()
