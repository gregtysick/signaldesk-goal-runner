"""Deterministic checks after review, before task acceptance. No model calls."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from .pilot import digest, relative_file, safe_path, save
from .state import StateError


TEST_MAIN = '''import json, os, sys, unittest
sys.dont_write_bytecode = True
sys.path.insert(0, os.getcwd())
suite = unittest.defaultTestLoader.discover('.', pattern='test*.py')
count = suite.countTestCases()
result = unittest.TextTestRunner(verbosity=2).run(suite)
summary = dict(tests=count, run=result.testsRun, failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped), expected_failures=len(result.expectedFailures), unexpected_successes=len(result.unexpectedSuccesses))
print('BVGR_TEST_RESULT=' + json.dumps(summary), flush=True)
sys.exit(0 if count > 0 and result.wasSuccessful() else 1)
'''


def execute(root: Path, task: dict, artifacts: dict, review_run: str, runtime: dict | None):
    checks = task.get("checks", [])
    if not checks:
        return None
    root = safe_path(root)
    directory = relative_file(root, "runs/" + review_run + "/checks-" + uuid.uuid4().hex)
    directory.mkdir()
    receipt = {"passed": True, "artifacts": artifacts, "checks": checks, "results": []}
    if "python-syntax" in checks:
        errors = []
        for name in artifacts:
            if name.endswith(".py"):
                try:
                    ast.parse(relative_file(root / "workspace", name).read_bytes().decode("utf-8-sig"), filename=name)
                except (SyntaxError, UnicodeError) as exc:
                    errors.append(str(exc))
        receipt["results"].append({"kind": "python-syntax", "passed": not errors, "errors": errors})
        receipt["passed"] = not errors
    if "python-unittest" in checks and receipt["passed"]:
        if os.name != "nt" or not runtime:
            raise StateError("Python test execution needs the qualified Windows check runtime")
        executable = safe_path(Path(runtime["executable"]))
        if not executable.is_absolute() or digest(executable.read_bytes()) != runtime["executable_sha256"]:
            raise StateError("check-runtime executable changed")
        command = [str(executable), "sandbox", "-P", ":read-only", "-C", str(root / "workspace"),
                   "--", sys.executable, "-B", "-I", "-c", TEST_MAIN]
        save(directory / "started.json", {"command": command, "artifacts": artifacts})
        (directory / "stdin").write_bytes(b"")
        from .windows_job import run
        try:
            code = run(command, cwd=root / "workspace", env=dict(os.environ), stdin_path=directory / "stdin",
                       stdout_path=directory / "stdout.log", stderr_path=directory / "stderr.log", timeout=30)
        except subprocess.TimeoutExpired as exc:
            raise StateError("test execution exceeded its local process deadline; inspect retained logs") from exc
        stdout = (directory / "stdout.log").read_bytes().decode("utf-8", errors="replace")
        stderr = (directory / "stderr.log").read_bytes().decode("utf-8", errors="replace")
        markers = [line[len("BVGR_TEST_RESULT="):] for line in stdout.splitlines() if line.startswith("BVGR_TEST_RESULT=")]
        if len(markers) != 1:
            raise StateError("test process returned no unique result; inspect check logs")
        summary = json.loads(markers[0])
        if (not isinstance(summary, dict) or any(type(summary.get(k)) is not int or summary[k] < 0
                for k in ("tests", "run", "failures", "errors", "skipped", "expected_failures", "unexpected_successes"))):
            raise StateError("invalid deterministic test result")
        passed = (code == 0 and summary["tests"] == summary["run"] and summary["tests"] >= task.get("minimum_tests", 1)
                  and all(summary[k] == 0 for k in ("failures", "errors", "skipped", "expected_failures", "unexpected_successes")))
        receipt["passed"] = passed
        receipt["results"].append({"kind": "python-unittest", "passed": passed, "exit": code, "summary": summary,
                                   "stdout_sha256": digest((directory / "stdout.log").read_bytes()),
                                   "stderr_sha256": digest((directory / "stderr.log").read_bytes()),
                                   "failure_detail": (stderr + stdout)[-12000:] if not passed else ""})
    path = directory / "result.json"
    save(path, receipt)
    return {"path": path.relative_to(root).as_posix(), "sha256": digest(path.read_bytes()), **receipt}
